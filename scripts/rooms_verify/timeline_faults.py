"""Read from another replica after missing a wake, a response or the last cursor frame."""

# ruff: noqa: S101 -- the assertions define this acceptance scenario.
from __future__ import annotations

import asyncio
import json
import os
import time
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from app.models.room_journal import RoomCommandReceipt, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.token_usage import TokenUsage
from room_http import checked
from sqlalchemy import func, select
from timeline_client import Observation, command, command_input, observe, post
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


def _is_cursor(frame: dict) -> bool:
    return frame["type"] == "CUSTOM" and frame.get("name") == "moldy.room.cursor"


def _message(frame: dict, message_id: str) -> bool:
    return (
        frame["type"] == "CUSTOM"
        and frame.get("name") == "moldy.room.message"
        and frame["value"]["message"]["id"] == message_id
    )


def _failure_locations(exc: BaseException) -> list[dict]:
    from timeline_answer import ProtectedRoomWorkerFailure

    if isinstance(exc, BaseExceptionGroup):
        return [location for child in exc.exceptions for location in _failure_locations(child)]
    # Record only code locations. A provider's exception may include the room text.
    frames = [
        f"{Path(frame.filename).name}:{frame.lineno}"
        for frame in traceback.extract_tb(exc.__traceback__)
        if Path(frame.filename).name.startswith(("room_", "work_", "timeline_"))
    ]
    failure: dict[str, Any] = {"type": type(exc).__name__, "frames": frames[-5:]}
    if isinstance(exc, ProtectedRoomWorkerFailure):
        failure["worker_states"] = exc.worker_states
    return [failure]


async def _apply(stream: Observation, receipt: dict) -> str:
    """Apply a complete visible group; an unacknowledged partial group has no resume cursor."""
    key = receipt["messageId"]
    first = await stream.read_until(lambda frame: _message(frame, key))
    assert first["value"]["message"]["version"] == receipt["messageVersion"]
    cursor = await stream.read_until(_is_cursor)
    assert sum(_message(frame, key) for frame in stream.received) == 1
    assert any(
        frame.get("type") == "TEXT_MESSAGE_END" and frame.get("messageId") == key
        for frame in stream.received
    )
    return cursor["value"]["cursor"]


async def _snapshot(client: httpx.AsyncClient, room_id: UUID) -> dict:
    r = await checked(client, "GET", f"/api/rooms/{room_id}/snapshot", 200)
    assert "no-store" in r.headers["cache-control"]
    result = r.json()
    assert result["roomId"] == str(room_id)
    assert result["cursor"]
    return result


async def _db_messages(fx: WorkFixture) -> dict[str, int]:
    async with fx.db() as db:
        rows = (
            await db.execute(
                select(RoomMessageVersion.message_id, func.max(RoomMessageVersion.version))
                .where(RoomMessageVersion.room_id == fx.room_id)
                .group_by(RoomMessageVersion.message_id)
            )
        ).all()
        for model in (RoomRequest, RoomAssignment, RoomAssignmentRun, TokenUsage):
            amount = await db.scalar(
                select(func.count()).select_from(model).where(model.room_id == fx.room_id)
            )
            assert amount == 0, "Human-only commands or replay created work or usage"
        return {str(row[0]): row[1] for row in rows}


async def _lost_receipt(
    fx: WorkFixture, writer: httpx.AsyncClient, second: httpx.AsyncClient
) -> dict:
    key = uuid4()
    payload = command_input(
        fx.room_id,
        "room_post",
        key,
        text="응답을 받지 못한 게시",
        audience="humans",
        recipientIds=[],
    )
    async with writer.stream("POST", f"/api/rooms/{fx.room_id}/commands", json=payload) as response:
        # Close the real socket after successful headers. The client consumes no body or receipt.
        assert response.status_code == 200
    async with fx.db() as db:
        saved = (
            await db.execute(
                select(RoomCommandReceipt.id).where(
                    RoomCommandReceipt.room_id == fx.room_id,
                    RoomCommandReceipt.command_id == key,
                )
            )
        ).scalar_one()
    receipt, _ = await command(second, fx.room_id, payload)
    assert receipt["receiptId"] == str(saved)
    return receipt


async def _exchange(fx: WorkFixture, stack: TimelineStack) -> dict:
    transcripts = []
    other = replace(fx, api_base=stack.api_bases[1])
    room = fx.room_id
    async with (
        fx.client("requester") as a,
        other.client("requester") as b,
        other.client("manager") as manager,
    ):
        baseline = await _snapshot(a, room)
        assert not baseline["messages"]
        lost = await _lost_receipt(fx, a, b)
        # The post falls between the snapshot and this HTTP connection.
        async with observe(a, room, after=baseline["cursor"]) as one:
            applied = await _apply(one, lost)
            # Terminate the dedicated LISTEN connection while the reader is subscribed.
            disconnected = await stack.observations.interrupt_listener(0)
            silent = await post(b, room, "알림 복구 중 게시")
            applied = await _apply(one, silent)
            applied_at = time.monotonic_ns()
            async with asyncio.timeout(3):
                while True:
                    sample = (await stack.measure())["replicas"][0]
                    if sample["time_ns"] >= applied_at:
                        break
                    await asyncio.sleep(0.025)
            assert not sample["listener_ready"], (
                "The listener recovered before the missed-wake read"
            )
            commit_at = await stack.commit_time(room, UUID(silent["messageId"]))
            assert disconnected["interrupted_ns"] < commit_at <= applied_at
            half = await post(b, room, "프레임 적용 경계 검수")
            await one.read_until(lambda f: _message(f, half["messageId"]))
            assert one.cursor == applied
            transcripts.append(one.received)
        # Only the cursor applied before the dropped group is kept by this reader.
        await stack.restart_replica(0)
        async with observe(b, room, after=applied) as two:
            await _apply(two, half)
            transcripts.append(two.received)
        # A different authorized member cannot use this requester's cursor.
        denial = await checked(
            manager, "GET", f"/api/rooms/{room}/ag-ui", 409, params={"after": applied}
        )
        assert denial.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"
        visible = await _snapshot(b, room)
        assert len(visible["messages"]) == len({r["id"] for r in visible["messages"]})
        versions = {r["id"]: r["version"] for r in visible["messages"]}
        assert (
            versions
            == await _db_messages(fx)
            == {r["messageId"]: r["messageVersion"] for r in (lost, silent, half)}
        )
        fresh = await _snapshot(a, room)
        assert {r["id"]: r["version"] for r in fresh["messages"]} == versions
    verified = await stack.verify_transcripts(transcripts)
    return {
        "committed_message_versions": len(versions),
        "sdk_checked_observations": verified,
        "durable_receipts_after_response_loss": 1,
        "previous_listener_disconnected": bool(disconnected),
        "commit_and_apply_while_listener_down": True,
        "missed_wake_commit_to_apply_ms": round((applied_at - commit_at) / 1_000_000, 3),
        "distinct_replicas_used": 2,
        "wrong_viewer_status": denial.status_code,
        "replayed_requests": 0,
        "replayed_assignments": 0,
        "replay_usage_rows": 0,
    }


async def verify(fixture: WorkFixture, stack: TimelineStack, output: Path) -> dict[str, Any]:
    from timeline_approval_overlap import verify_approval_overlap
    from timeline_command_races import verify_command_races
    from timeline_connection_wait import verify_connection_wait
    from timeline_faults_approval import verify_approval, verify_question_replay
    from timeline_faults_backpressure import verify as backpressure
    from timeline_faults_fragments import verify_fragments
    from timeline_faults_membership import verify as membership
    from timeline_faults_private import verify_private

    probes: dict[str, Callable[[WorkFixture], Awaitable[dict]]] = {
        "response_and_wake_loss": lambda fx: _exchange(fx, stack),
        "revocation": lambda fx: membership(fx, stack, output),
        "private_activity": lambda fx: verify_private(fx, stack, output),
        "progressive_fragments": lambda fx: verify_fragments(fx, stack, output),
        "backpressure": lambda fx: backpressure(fx, stack, output),
        "command_races": lambda fx: verify_command_races(fx, stack.api_bases[1]),
        "approval": lambda fx: verify_approval(fx, stack),
        "native_question": lambda fx: verify_question_replay(fx, stack),
        "approval_overlap": lambda fx: verify_approval_overlap(fx, stack),
        "connection": lambda fx: verify_connection_wait(fx, stack, output),
    }
    if selected := os.environ.get("ROOMS_VERIFY_FAULT_CHECKS"):
        names = selected.split(",")
        if any(name not in probes for name in names):
            raise ValueError("Unknown Rooms faults check")
        probes = {name: probes[name] for name in names}
    evidence: dict[str, Any] = {}
    failures: list[Exception] = []
    record = output / "faults.json"
    for name, probe in probes.items():
        try:
            evidence[name] = await probe(await fixture.sibling_room())
        except Exception as exc:  # noqa: BLE001 -- isolated rooms; finish every independent check
            exc.add_note(f"Rooms fault scenario: {name}")
            failures.append(exc)
            evidence[name] = {"failed": _failure_locations(exc)}
        record.write_text(json.dumps(evidence, indent=2) + "\n")
    if failures:
        raise ExceptionGroup("Room recovery acceptance failed", failures)
    return evidence
