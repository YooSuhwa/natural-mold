"""R13: deliver an authorized supplement at a later model call of the same running turn."""

# ruff: noqa: S101 -- each assertion is a native acceptance condition.
from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.agent_runtime.e2e_scripted_model import TOKEN_USAGE_CONTENT, TOKEN_USAGE_MARKER
from app.conversation_gate.room_model_supplements import supplement_reply_digest
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, ROOM_CONTROL_VERSION
from app.conversation_runs.site import ROOM_TEXT_CONTROL_JOB
from app.models.conversation import Conversation
from app.models.room_result import RoomAssignmentResult
from app.services.ag_ui_journal import read_journal_page
from timeline_clock_followup import clock_steer_enabled
from timeline_followup import _ledger, _settled
from timeline_followup_observer import EMAILS, SUPPLEMENT
from timeline_policy_commands import Command, accepted, post, require_status
from timeline_policy_reads import _page
from timeline_policy_storage import _snapshot, verify_room_storage
from timeline_policy_worker import observed
from timeline_retry_observer import HOLD, PROBE_EMAILS, PROBE_MARKERS

if TYPE_CHECKING:
    from psycopg.rows import DictRow
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


async def _first_call(fx: WorkFixture, root: UUID, observations: Path) -> DictRow:
    async with asyncio.timeout(120):
        while True:
            rows = await asyncio.to_thread(_ledger, fx, root)
            assert 1 <= len(rows) <= 2, "Unexpected unrequested attempt"
            newest = rows[-1]
            if len(rows) == 2:
                assert newest["status"] not in {"failed", "canceled", "rejected"}
                if any(
                    entry["run"] == str(newest["run_id"]) and entry["kind"] == "r19_model_input"
                    for entry in observed(observations)
                ):
                    assert newest["run_status"] == newest["status"] == "running"
                    assert newest["turn_kind"] == "automatic"
                    assert newest["run_count"] == 2
                    assert newest["auto_run_streak"] == 1
                    assert newest["job_type"] == ROOM_TEXT_CONTROL_JOB
                    metadata = newest["run_metadata"]
                    assert metadata[ROOM_CONTROL_METADATA_KEY] == ROOM_CONTROL_VERSION
                    assert metadata["feature_settings"]["chat.steer"] is True
                    assert metadata["room_followup_handler"]
                    return newest
            await asyncio.sleep(0.15)
    raise AssertionError("Provider did not reach the first call of the active v5 turn")


def _check_source(fx: WorkFixture, old: DictRow, receipt_id: UUID, *, dispatched: bool) -> None:
    with _snapshot(fx) as db:
        [row] = db.execute(
            """SELECT s.id,s.receipt_id,s.request_id,s.task_id,s.assignment_id,s.requester_user_id,
                   s.body,s.body_digest,s.placement,s.source_run_id,s.source_input_id,s.sequence_no,
                   s.dispatched_at,s.dispatched_run_id,s.dispatched_model_call_id,s.confirmed_reply_digest,s.review_required_at,
                   c.operation,c.result
               FROM room_supplements s JOIN room_command_receipts c ON c.id=s.receipt_id
               WHERE s.room_id=%s ORDER BY s.sequence_no""",
            (fx.room_id,),
        )
        assert (row["receipt_id"], row["operation"], row["placement"]) == (
            receipt_id,
            "room_followup",
            "running",
        )
        assert row["requester_user_id"] == fx.requester_id
        assert (row["request_id"], row["task_id"], row["assignment_id"]) == (
            old["root"],
            old["task_id"],
            old["id"],
        )
        assert (row["source_run_id"], row["source_input_id"]) == (old["run_id"], old["input_id"])
        assert row["sequence_no"] == 1
        assert row["review_required_at"] is None
        assert SUPPLEMENT in row["body"]
        assert "[이메일]" in row["body"]
        assert EMAILS[1] not in row["body"]
        assert len(row["body_digest"]) == 64
        assert SUPPLEMENT not in str(row["result"])
        if dispatched:
            assert row["dispatched_run_id"] == old["run_id"]
            assert row["dispatched_model_call_id"]
            assert row["dispatched_at"] is not None
            assert len(row["confirmed_reply_digest"]) == 64
        else:
            assert (
                row["dispatched_run_id"],
                row["dispatched_model_call_id"],
                row["dispatched_at"],
            ) == (None, None, None)
        [entry] = db.execute(
            """SELECT audience,recipient_user_id,request_id,assignment_id FROM room_events
               WHERE room_id=%s AND kind='supplement.accepted' AND origin_id=%s""",
            (fx.room_id, receipt_id),
        )
        assert (
            entry["audience"],
            entry["recipient_user_id"],
            entry["request_id"],
            entry["assignment_id"],
        ) == (
            "requester",
            fx.requester_id,
            old["root"],
            old["id"],
        )


async def _verify_last_reply(fx: WorkFixture, row: DictRow, reviewer: Any) -> None:
    from app.models.room_supplement import RoomSupplement
    from sqlalchemy import select

    async with fx.db() as db:
        result = await db.get_one(RoomAssignmentResult, row["result_id"])
        assert result.body == TOKEN_USAGE_CONTENT
        conversation = await db.get_one(Conversation, result.conversation_id)
        call_id, digest = (
            await db.execute(
                select(
                    RoomSupplement.dispatched_model_call_id, RoomSupplement.confirmed_reply_digest
                ).where(
                    RoomSupplement.room_id == fx.room_id,
                    RoomSupplement.dispatched_run_id == row["run_id"],
                )
            )
        ).one()
        assert call_id is not None
        assert digest is not None
        page = await read_journal_page(
            db, conversation=conversation, physical_run_id=row["run_id"], after=result.ordinal - 1
        )
        assert page.entries
        assert page.entries[0].ordinal == result.ordinal
        assert not page.gap
        event = page.entries[0].events[result.frame]
        assert event["method"] == "messages"
        assert not event["namespace"]
        assert supplement_reply_digest(row["run_id"], call_id, event["data"]["id"]) == digest
    panel = await _page(reviewer, fx.room_id, row["id"])
    [preview] = [
        item
        for item in panel["items"]
        if item["kind"] == "result" and item["id"] == str(row["result_id"])
    ]
    assert preview["body"] == TOKEN_USAGE_CONTENT


def _check_provider(observations: Path, run_id: UUID) -> None:
    rows = [row for row in observed(observations) if row["run"] == str(run_id)]
    assert not any(
        row["kind"] in {"r13_invalid_input", "r19_invalid_input", "r19_barrier_timeout"}
        for row in rows
    )
    calls = [row for row in rows if row["kind"] in {"model_stream", "model_generate"}]
    # The real scripted model can call its own generator from its stream implementation.
    streams = sum(row["kind"] == "model_stream" for row in calls)
    assert (streams or len(calls)) == 2, "Expected exactly two outer calls in this physical run"
    markers = [
        (row["kind"], row["count"])
        for row in rows
        if row["kind"] in {"r13_model_input", "r19_model_input"}
    ]
    assert len(markers) == len(calls), "Every provider entry must have an inspected input"
    assert list(dict.fromkeys(markers)) == [("r19_model_input", 1), ("r13_model_input", 2)]
    assert markers == sorted(markers, key=lambda marker: marker[1]), (
        "Original input returned after supplement"
    )


async def verify_running_followup(fixture: WorkFixture, stack: TimelineStack) -> dict[str, Any]:
    fx = await fixture.sibling_room()
    peer = replace(fx, api_base=stack.api_bases[1])
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    pause = directory / HOLD
    async with (
        clock_steer_enabled(fx),
        fx.client() as writer,
        peer.client() as replica,
        fx.client("manager") as manager,
    ):
        posted = await accepted(
            post(
                fx.room_id,
                f"{PROBE_MARKERS[0]}. 문의 {PROBE_EMAILS[0]}",
                fx.agent_a,
            ),
            writer,
        )
        root = UUID(posted["requestId"])
        [initial] = await _settled(fx, root, 1)
        pause.touch(mode=0o600, exist_ok=False)
        try:
            retry = Command(
                fx.room_id,
                uuid4(),
                {
                    "operation": "room_retry",
                    "assignmentId": str(initial["id"]),
                    "messageId": posted["messageId"],
                    "expectedVersion": 1,
                },
            )
            await accepted(retry, writer)
            current = await _first_call(fx, root, directory)
            followup = Command(
                fx.room_id,
                uuid4(),
                {
                    "operation": "room_followup",
                    "assignmentId": str(current["id"]),
                    "text": f"{SUPPLEMENT}. {TOKEN_USAGE_MARKER}. 문의 {EMAILS[1]}",
                },
            )
            require_status(await followup.send(manager), 404)
            require_status(
                await replace(
                    followup, fields={**followup.fields, "assignmentId": str(initial["id"])}
                ).send(replica),
                409,
            )
            first, repeated = await asyncio.gather(
                accepted(followup, writer), accepted(followup, replica)
            )
            assert first == repeated
            assert first["assignmentId"] == str(current["id"])
            assert first["workStatus"] == "waiting"
            assert first["requestId"] == str(root)
            assert first["taskId"] == str(current["task_id"])
            require_status(
                await replace(
                    followup, fields={**followup.fields, "text": "A different instruction"}
                ).send(writer),
                409,
            )
            await asyncio.to_thread(
                _check_source, fx, current, UUID(first["receiptId"]), dispatched=False
            )
            _, active = await asyncio.to_thread(_ledger, fx, root)
            assert active["run_id"] == current["run_id"]
            assert active["run_status"] == "running"
            assert active["auto_run_streak"] == 1
            assert active["run_count"] == 2
        finally:
            pause.unlink(missing_ok=True)
        _, final = await _settled(fx, root, 2)
        assert first == await accepted(followup, replica)
        assert (final["id"], final["run_id"], final["input_id"]) == (
            current["id"],
            current["run_id"],
            current["input_id"],
        )
        assert final["is_current"]
        assert final["turn_kind"] == "automatic"
        assert final["auto_run_streak"] == 1
        assert final["run_count"] == 2
        assert final["attempts"] == 1
        assert final["worker_instance_id"] == current["worker_instance_id"]
        assert SUPPLEMENT not in str(final["input_payload"]), (
            "An admitted initial input was overwritten"
        )
        _check_provider(directory, final["run_id"])
        await _verify_last_reply(fx, final, replica)
        await asyncio.to_thread(
            _check_source, fx, current, UUID(first["receiptId"]), dispatched=True
        )
        await verify_room_storage(fx, raw_markers=(PROBE_EMAILS[0], EMAILS[1]))
    return {
        "policy": "enforce_redact_schift",
        "captured_and_live_steer": True,
        "outer_model_calls_in_target_run": 2,
        "extra_physical_runs_on_steer": 0,
        "physical_run_count_before_after": [2, 2],
        "auto_run_streak_before_after": [1, 1],
        "persisted_running_supplements": 1,
        "dispatched_to_original_run": True,
        "confirmed_second_reply_matches_requester_preview": True,
        "authorized_receipts_equal": True,
        "manager_status": 404,
        "stale_status": 409,
        "key_conflict_status": 409,
    }
