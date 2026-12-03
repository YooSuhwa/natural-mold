"""S11: stall one authenticated sender and recover from its last applied cursor."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx
from app.models.room_work import RoomAssignment, RoomMessage
from sqlalchemy import func, select
from timeline_performance_reader import RoomReader, connections
from timeline_performance_trials import await_publications, deliveries, post_once, readers_for
from timeline_performance_window import Timing

if TYPE_CHECKING:
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


@dataclass
class _User:
    clients: tuple[httpx.AsyncClient, httpx.AsyncClient]

    def client(self, replica: int) -> httpx.AsyncClient:
        return self.clients[replica]


async def _consistent_versions(fixture: WorkFixture, users: list[_User], posts: list[Any]) -> int:
    expected = {post.message_id: 1 for post in posts}
    async with fixture.db() as db:
        rows = (
            await db.execute(
                select(RoomMessage.id, RoomMessage.current_version).where(
                    RoomMessage.room_id == fixture.room_id
                )
            )
        ).all()
        actual = {str(key): version for key, version in rows}
        assignments = await db.scalar(
            select(func.count())
            .select_from(RoomAssignment)
            .where(RoomAssignment.room_id == fixture.room_id)
        )
    if expected != actual or assignments != 0:
        raise AssertionError(
            "Recovering readers changed the room's durable messages or assignments"
        )
    for replica, user in enumerate(users):
        response = await user.client(replica).get(f"/api/rooms/{fixture.room_id}/snapshot")
        response.raise_for_status()
        messages = response.json()["messages"]
        visible = {item["id"]: item["version"] for item in messages}
        if len(visible) != len(messages) or visible != actual:
            raise AssertionError("A recipient snapshot did not match the approved DB versions")
    return len(actual)


async def _save(path: Path, report: dict) -> None:
    await asyncio.to_thread(path.write_text, json.dumps(report, indent=2) + "\n", encoding="ascii")


async def _clear(stack: TimelineStack, room: str, report: dict, path: Path) -> None:
    keys = (
        "room_subscribers",
        "room_queues",
        "queued_outbound",
        "queued_bytes",
        "room_db_sections",
    )
    deadline = time.monotonic() + 12
    while True:
        sample = await stack.measure()
        replicas = [
            {**{k: row[k] for k in keys}, "target_room_loops": row["room_readers"].get(room, 0)}
            for row in sample["replicas"]
        ]
        report["last_cleanup"] = {"replicas": replicas, "idle_txns": sample["idle_in_transaction"]}
        if not any(any(row.values()) for row in replicas) and not sample["idle_in_transaction"]:
            return
        if time.monotonic() >= deadline:
            if stack.observations is not None:
                report["idle_transaction_details"] = await stack.observations.idle_transactions()
            await _save(path, report)
            raise TimeoutError("Room recovery did not release all subscriptions or transactions")
        await asyncio.sleep(0.15)


async def _stall(
    stack: TimelineStack, readers: list[RoomReader], client: httpx.AsyncClient, timing: Timing
) -> tuple[list[Any], set[str], str, dict]:
    room = readers[0].room_id
    lagging, *healthy = readers
    tag = str(uuid4())
    lagging.probe_tag = tag
    for reader in readers:
        reader.capture = True
    obs = stack.observations
    if obs is None:
        raise RuntimeError("The fault requires an observed two-replica stack")
    async with connections(readers, seconds=30, simultaneous=False):
        warm = await post_once(client, room)
        await await_publications(readers, [warm], time.monotonic() + 10)
        before = await stack.measure()
        posts = []
        await obs.delay_writes(0, tag)
        try:
            posts.append(await post_once(client, room))
            await obs.wait_blocked(0, tag, seconds=5)
            for _ in range(timing.queue_age_ms // 1000 + 3):
                await asyncio.sleep(1)
                posts.append(await post_once(client, room))
            await await_publications(healthy, posts, time.monotonic() + 10)
            after = await stack.measure()
            overflows = [
                r["slow_overflows"] - b["slow_overflows"]
                for r, b in zip(after["replicas"], before["replicas"], strict=True)
            ]
            if overflows != [1, 0]:
                raise AssertionError(
                    f"Only one reader on the first replica may overflow: {overflows}"
                )
            latency = await deliveries(stack, healthy, posts)
            if latency["p95"] > timing.latency_ms:
                raise AssertionError(f"Healthy readers exceeded {timing.latency_ms} ms p95")
            if all(post.message_id in lagging.applied for post in posts):
                raise AssertionError("The slow recipient had no unapplied messages")
        finally:
            await obs.resume_writes(0, tag)
        async with asyncio.timeout(8):
            while not lagging.closed_ns:  # noqa: ASYNC110 -- read task closes at the server's EOF
                await asyncio.sleep(0.05)
        # A previously in-flight frame can complete as the fault is released. Use the
        # actual last acknowledged group at EOF, and demand that recovery has work to do.
        applied_before_close = set(lagging.applied)
        applied_cursor = lagging.cursor
        if (
            len(applied_before_close) >= len(posts) + 1
            or warm.message_id not in applied_before_close
        ):
            raise AssertionError("The slow stream did not retain a partial, acknowledged history")
        if any(reader.closed_ns for reader in healthy):
            raise AssertionError("Stalling one subscription also closed a healthy stream")
        expected = {p.message_id for p in [warm, *posts]}
        if any(set(reader.applied) != expected for reader in healthy):
            raise AssertionError("Healthy streams failed to apply exactly the durable messages")
    verified = await stack.verify_transcripts([r.transcript for r in readers])
    return (
        [warm, *posts],
        applied_before_close,
        applied_cursor,
        {
            "overflow_by_replica": overflows,
            "healthy_readers": len(healthy),
            "healthy_apply_ms": latency,
            "sdk_transcripts_before_recovery": verified,
        },
    )


async def verify(fixture: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    """Use an otherwise empty room, two ordinary identities and three independent subscriptions."""
    path = output / "faults_backpressure.json"
    timing = Timing.configured()
    fixture = await fixture.sibling_room()
    observations = stack.observations
    if observations is None:
        raise RuntimeError("The fault requires an observed two-replica stack")
    initial_transactions = await observations.idle_transactions()
    async with AsyncExitStack() as owner:
        users: list[_User] = []
        for role in ("requester", "manager"):
            a = await owner.enter_async_context(fixture.client(role))
            b = await owner.enter_async_context(
                replace(fixture, api_base=stack.api_bases[1]).client(role)
            )
            users.append(_User((a, b)))
        # One same-replica healthy peer and one peer following the other replica continue reading.
        actors = [users[0], users[1], users[1]]
        readers = await readers_for(actors, [fixture.room_id] * len(actors))
        posts, already_applied, acknowledged, report = await _stall(
            stack, readers, users[1].client(1), timing
        )
        report["idle_transactions_before_admission"] = initial_transactions
        report["stage"] = "recovering"
        await _save(path, report)
        missing = [post for post in posts if post.message_id not in already_applied]
        recovered = RoomReader(users[0], fixture.room_id, 1, acknowledged, capture=True)
        async with connections([recovered], seconds=30, simultaneous=True):
            await await_publications([recovered], missing, time.monotonic() + timing.reconnect)
            if set(recovered.applied) != {p.message_id for p in missing}:
                raise AssertionError("Reconnect repeated an acknowledged message or missed a post")
        report["sdk_transcripts_after_recovery"] = await stack.verify_transcripts(
            [recovered.transcript]
        )
        report["verified_db_versions"] = await _consistent_versions(fixture, users, posts)
        report["acknowledged_before_disconnect"] = len(already_applied)
        report["replayed_posts"] = len(missing)
        report["stage"] = "checking_cleanup"
        await _save(path, report)
        await _clear(stack, str(fixture.room_id), report, path)
        report["stage"] = "passed"
        await _save(path, report)
    return {**report, "active_subscriptions_after_close": 0, "idle_transactions_after_close": 0}
