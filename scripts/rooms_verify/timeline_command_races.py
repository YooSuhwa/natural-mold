"""Race two independent product command sessions and compare their receipts with PostgreSQL."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import psycopg
from timeline_policy_commands import Command, post, require_status
from work_fixture_seed import _isolated_admin

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import httpx
    from work_fixtures import WorkFixture


# Holding the Room row forces overlapping commit transactions even on fast hardware.
# One writer may wait for the other writer's tenant lock rather than the Room itself.
_WAITERS = """
WITH RECURSIVE blocked(pid) AS (
    SELECT pg_backend_pid()
    UNION
    SELECT activity.pid FROM pg_stat_activity AS activity
    JOIN blocked ON blocked.pid = ANY(pg_blocking_pids(activity.pid))
    WHERE activity.datname = current_database()
)
SELECT count(*) FROM blocked WHERE pid <> pg_backend_pid()
"""


@asynccontextmanager
async def _admin(fixture: WorkFixture) -> AsyncIterator[psycopg.AsyncConnection]:
    _isolated_admin(fixture.api_base)
    async with await psycopg.AsyncConnection.connect(
        os.environ["ROOMS_FIXTURE_ADMIN_URL"]
    ) as db:
        yield db


async def _both_waiting(
    db: psycopg.AsyncConnection, tasks: list[asyncio.Task[httpx.Response]]
) -> None:
    async with asyncio.timeout(15):
        while True:
            for task in tasks:
                if task.done():
                    result = await task
                    raise AssertionError(
                        f"A writer returned {result.status_code} before reaching the race barrier"
                    )
            await db.execute("SELECT pg_stat_clear_snapshot()")
            row = await (await db.execute(_WAITERS)).fetchone()
            if row and row[0] >= 2:
                return
            await asyncio.sleep(0.04)


async def _race(
    fixture: WorkFixture,
    first: httpx.AsyncClient,
    second: httpx.AsyncClient,
    command_a: Command,
    command_b: Command,
) -> tuple[httpx.Response, httpx.Response]:
    # Contexts exit right to left, so PostgreSQL releases the Room before task completion.
    async with _admin(fixture) as db, asyncio.TaskGroup() as writers, db.transaction():
        lock = await db.execute(
            "SELECT id FROM rooms WHERE id = %s FOR UPDATE", (fixture.room_id,)
        )
        if await lock.fetchone() != (fixture.room_id,):
            raise AssertionError("The race fixture Room disappeared")
        writer_a = writers.create_task(command_a.send(first))
        writer_b = writers.create_task(command_b.send(second))
        await _both_waiting(db, [writer_a, writer_b])
    return writer_a.result(), writer_b.result()


async def verify_command_races(fixture: WorkFixture, api_b: str) -> dict:
    """Use a fresh sibling Room, two separately logged-in sessions, and two API replicas."""
    if fixture.api_base == api_b:
        raise ValueError("Two different replica endpoints are required")
    peer = replace(fixture, api_base=api_b)
    command = post(fixture.room_id, "Race fixture human-only message")
    async with fixture.client() as first, peer.client() as second:
        responses = await _race(fixture, first, second, command, command)
        receipts = [command.receipt(response) for response in responses]
        if receipts[0] != receipts[1] or command.fields["text"] in str(receipts):
            raise AssertionError(
                "Identical commands did not yield the same content-free receipt"
            )
        message_id = UUID(receipts[0]["messageId"])
        conflict = replace(
            command, fields={**command.fields, "text": "Different race fixture payload"}
        )
        denied = await conflict.send(second)
        require_status(denied, 409, "ROOM_COMMAND_CONFLICT")
        if (
            conflict.fields["text"] in denied.text
            or command.fields["text"] in denied.text
        ):
            raise AssertionError("The conflict disclosed submitted or existing text")

        edits = [
            Command(
                fixture.room_id,
                uuid4(),
                {
                    "operation": "room_edit",
                    "messageId": str(message_id),
                    "expectedVersion": 1,
                    "text": body,
                },
            )
            for body in ("First synthetic revision", "Second synthetic revision")
        ]
        outcomes = await _race(fixture, first, second, edits[0], edits[1])
        if sorted(response.status_code for response in outcomes) != [200, 409]:
            raise AssertionError(
                f"Expected one accepted edit, got {[r.status_code for r in outcomes]}"
            )
        winner = 0 if outcomes[0].is_success else 1
        require_status(outcomes[1 - winner], 409, "ROOM_MESSAGE_CHANGED")
        edit_receipt = edits[winner].receipt(outcomes[winner])
        if (
            edit_receipt["messageId"] != str(message_id)
            or edit_receipt["messageVersion"] != 2
        ):
            raise AssertionError(
                "The winning edit did not acknowledge the next immutable version"
            )
        repeated = command.receipt(await command.send(second))
        if repeated != receipts[0]:
            raise AssertionError(
                "A same-key retry after editing did not replay the original receipt"
            )

    async with _admin(fixture) as db:
        stored = await (
            await db.execute(
                "SELECT version, state, body FROM room_message_versions "
                "WHERE room_id = %s AND message_id = %s ORDER BY version",
                (fixture.room_id, message_id),
            )
        ).fetchall()
        durable = await (
            await db.execute(
                "SELECT command_id, id FROM room_command_receipts WHERE room_id = %s",
                (fixture.room_id,),
            )
        ).fetchall()
        events = await (
            await db.execute(
                "SELECT kind, message_version FROM room_events WHERE room_id = %s AND message_id = %s ORDER BY seq",
                (fixture.room_id, message_id),
            )
        ).fetchall()
        work = await (
            await db.execute(
                "SELECT count(*) FROM room_requests WHERE room_id = %s",
                (fixture.room_id,),
            )
        ).fetchone()
    if stored != [
        (1, "posted", command.fields["text"]),
        (2, "edited", edits[winner].fields["text"]),
    ]:
        raise AssertionError(
            "The Room's stored revisions disagree with the winning command"
        )
    if set(durable) != {
        (command.request_id, UUID(receipts[0]["receiptId"])),
        (edits[winner].request_id, UUID(edit_receipt["receiptId"])),
    }:
        raise AssertionError(
            "Duplicates or rejected commands created additional receipts"
        )
    if (
        events != [("message.posted", 1), ("message.edited", 2)]
        or work is None
        or work[0] != 0
    ):
        raise AssertionError("Human-only commands produced unexpected events or work")
    return {
        "replicas": 2,
        "separate_sessions": 2,
        "observed_waiting_writers_per_race": 2,
        "duplicate_post_statuses": [r.status_code for r in responses],
        "conflicting_post_status": denied.status_code,
        "parallel_edit_statuses": sorted(r.status_code for r in outcomes),
        "original_receipt_replayed_after_edit": True,
        "committed_receipts": len(durable),
        "message_versions": len(stored),
        "message_events": len(events),
        "work_requests": work[0],
    }
