"""Check a requester's private result on an otherwise idle, genuinely subscribed Room."""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.models.conversation_run import ConversationRun
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services.room_journal import EVENT_KINDS
from room_http import checked
from sqlalchemy import select
from timeline_client import Observation, observe, post
from timeline_faults_membership import _applied, _marker, _require, _snapshot

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    import httpx
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


async def _reject_scope_swap(client: httpx.AsyncClient, room: UUID, assignment: UUID) -> None:
    summary = f"/api/rooms/{room}"
    detail = f"{summary}/assignments/{assignment}"
    summary_page = (await checked(client, "GET", f"{summary}/snapshot", 200)).json()
    detail_page = (await checked(client, "GET", f"{detail}/snapshot", 200)).json()
    for path, wrong in ((detail, summary_page), (summary, detail_page)):
        async with client.stream("GET", f"{path}/ag-ui", params={"after": wrong["cursor"]}) as r:
            _require(r.status_code == 409, f"Cross-scope cursor returned {r.status_code}")
            await r.aread()
            _require(
                r.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED",
                "Switching scopes must require a fresh snapshot",
            )
    # Re-read and open the matching summary. The following detail observation does the
    # same on the other scope and stays open through the actual private publication.
    page = await _snapshot(client, room)
    async with observe(client, room, after=page["cursor"]):
        pass


@asynccontextmanager
async def _details(
    client: httpx.AsyncClient, room: UUID, assignment: UUID
) -> AsyncIterator[Observation]:
    path = f"/api/rooms/{room}/assignments/{assignment}"
    page = (await checked(client, "GET", path + "/snapshot", 200)).json()
    _require(not page["items"], "The requester already received an item before publication")
    async with client.stream(
        "GET", path + "/ag-ui", params={"after": page["cursor"]}, timeout=None
    ) as response:
        _require(response.status_code == 200, f"Assignment stream returned {response.status_code}")
        stream = Observation(response, room)
        event = await stream.read_until(lambda _: True)
        _require(
            event["type"] == "RUN_STARTED" and event["threadId"] == str(room),
            "Wrong assignment observation scope",
        )
        yield stream


async def _journal(fixture: WorkFixture, *, after: int = 0) -> list[RoomEvent]:
    async with fixture.db() as db:
        return list(
            await db.scalars(
                select(RoomEvent)
                .where(RoomEvent.room_id == fixture.room_id, RoomEvent.seq > after)
                .order_by(RoomEvent.seq)
            )
        )


async def _visible_state(client: httpx.AsyncClient, room: UUID) -> dict[str, Any]:
    detail = (await checked(client, "GET", f"/api/rooms/{room}", 200)).json()
    badge = (await checked(client, "GET", "/api/notifications/unread-count", 200)).json()
    snapshot = await _snapshot(client, room)
    # A fresh GET mints a new randomized opaque token even when its projection is unchanged.
    return {
        "messages": snapshot["messages"],
        "assignments": snapshot["assignments"],
        "items": snapshot["items"],
        "last_activity": detail["last_activity_at"],
        "badges": badge,
    }


async def _record_result_state(fx: WorkFixture, assignment: UUID, output: Path) -> None:
    """Keep only enumerated worker states and bounded counts from this one Room."""
    states = {
        "accepted",
        "approval",
        "budget",
        "canceled",
        "completed",
        "confirmed_retry",
        "failed",
        "held",
        "interrupted",
        "observe_interrupt",
        "pending",
        "queued",
        "rejected",
        "result_unknown",
        "running",
        "stale",
        "stop",
        "stop_cleanup",
        "turn",
        "waiting",
    }

    def safe(value: str | None) -> str | None:
        return value if value is None or value in states else "other"

    async with fx.db() as db:
        attempt = (
            await db.execute(
                select(
                    RoomAssignment.status, RoomAssignment.wait_reason, RoomAssignment.hold_reason
                ).where(RoomAssignment.room_id == fx.room_id, RoomAssignment.id == assignment)
            )
        ).one()
        delivery = await db.scalars(
            select(RoomDelivery.status).where(
                RoomDelivery.room_id == fx.room_id, RoomDelivery.assignment_id == assignment
            )
        )
        runs = await db.execute(
            select(RoomAssignmentRun.observed_status, ConversationRun.status)
            .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
            .where(
                RoomAssignmentRun.room_id == fx.room_id,
                RoomAssignmentRun.assignment_id == assignment,
            )
        )
        journal = await db.scalars(select(RoomEvent.kind).where(RoomEvent.room_id == fx.room_id))
        receipt = {
            "assignment": safe(attempt.status),
            "wait_reason": safe(attempt.wait_reason),
            "hold_reason": safe(attempt.hold_reason),
            "deliveries": dict(Counter(safe(value) for value in delivery)),
            "runs": [[safe(observed), safe(current)] for observed, current in runs],
            "journal_kinds": dict(
                Counter(value if value in EVENT_KINDS else "other" for value in journal)
            ),
        }
    path = output / "private-result-state.json"
    path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


async def verify_private(fixture: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    fx = await fixture.sibling_room()
    obs = stack.observations
    if obs is None:
        raise AssertionError("The fault case needs the two-replica observation wrapper")
    tag = str(uuid4())
    async with (
        fx.client("requester") as author,
        replace(fx, api_base=stack.api_bases[1]).client("manager") as observer,
        AsyncExitStack() as streams,
    ):
        async with obs.pause_results(fx.requester_id):
            receipt = await post(
                author, fx.room_id, "비공개 실행 결과를 확인합니다.", recipient_ids=(fx.agent_b,)
            )
            [target] = receipt["assignmentIds"]
            assignment = UUID(target)
            # Hold the ordinary scheduled publisher before it acquires DB resources. The
            # normal worker must have completed and the publisher must actually reach the pause.
            try:
                await obs.result_waiting(fx.requester_id)
            except TimeoutError:
                await _record_result_state(fx, assignment, output)
                raise
            async with asyncio.timeout(45):
                while True:
                    page = await _snapshot(observer, fx.room_id)
                    if any(
                        a["id"] == target and a["status"] == "completed"
                        for a in page["assignments"]
                    ):
                        break
                    await asyncio.sleep(0.25)
            member = await streams.enter_async_context(
                observe(observer, fx.room_id, after=page["cursor"], tag=tag)
            )
            await _reject_scope_swap(author, fx.room_id, assignment)
            requester = await streams.enter_async_context(_details(author, fx.room_id, assignment))
            marker = _marker("공개 상태 기준")
            await post(author, fx.room_id, marker)
            old_cursor = await _applied(member, marker)
            state = await _visible_state(observer, fx.room_id)
            _require(not state["items"], "Another member saw a private preview before publication")
            watermark = (await _journal(fx))[-1].seq
            after = time.monotonic_ns()
        item = await requester.read_until(
            lambda frame: (
                frame.get("name") == "moldy.room.item"
                and frame["value"]["item"]["kind"] == "result"
                and frame["value"]["item"]["assignmentId"] == target
            ),
            30,
        )
        await requester.read_until(lambda frame: frame.get("name") == "moldy.room.cursor")
        result = item["value"]["item"]
        _require(
            result.get("body") and result["status"] == "preview",
            "Requester did not receive the private result",
        )
        journal = await _journal(fx, after=watermark)
        _require(
            all(
                e.audience == "requester" and e.recipient_user_id == fx.requester_id
                for e in journal
            ),
            "Unrelated public events entered the private-only observation window",
        )
        _require(
            any(e.kind == "result.published" and e.assignment_id == assignment for e in journal),
            "The real worker result has no durable private event",
        )
        _require(
            await _visible_state(observer, fx.room_id) == state,
            "Private activity changed the other member's visible Room or badges",
        )
        _require(
            obs.sent_data_after(1, tag, after) == 0 and member.cursor == old_cursor,
            "The quiet reader received a private frame or a cursor",
        )
        # Delivery can still be in flight on the other replica; drain to the next public
        # barrier and confirm that this interval contains no concealed updates or cursors.
        barrier = _marker("공개 상태 재확인")
        before = len(member.received)
        await post(author, fx.room_id, barrier)
        await _applied(member, barrier)
        interval = member.received[before:]
        cursors = [f for f in interval if f.get("name") == "moldy.room.cursor"]
        _require(len(cursors) == 1, "The public reader advanced an extra cursor for private work")
        _require(
            not any(
                f.get("name") == "moldy.room.item"
                or f.get("type") in ("ACTIVITY_SNAPSHOT", "ACTIVITY_DELTA")
                for f in interval
            ),
            "An extra item or activity was delivered to the public reader",
        )
        _require(
            not any(
                str(result["id"]) in str(frame) or result["body"] in str(frame)
                for frame in interval
            ),
            "Private result identity or content leaked",
        )
        verified = await stack.verify_transcripts([member.received, requester.received])
    return {
        "private_result_received": 1,
        "summary_to_detail_cursor_status": 409,
        "detail_to_summary_cursor_status": 409,
        "correct_scope_reopened_after_snapshot": 2,
        "other_member_private_updates": 0,
        "other_member_private_cursors": 0,
        "other_member_activity_and_badges_unchanged": True,
        "verified_sdk_observations": verified,
        "scheduler_fault": "Pause target requester's result projection before DB acquisition",
    }
