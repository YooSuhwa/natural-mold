"""R13: a protected supplement reaches the first worker run of one already queued task."""

# ruff: noqa: S101 -- these assertions define the acceptance gate.
from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from timeline_followup import _ledger, _settled
from timeline_followup_observer import EMAILS, SUPPLEMENT
from timeline_policy_commands import Command, accepted, post, require_status
from timeline_policy_storage import _snapshot, verify_room_storage
from timeline_policy_worker import observed
from timeline_retry_observer import HOLD, PROBE_EMAILS, PROBE_MARKERS

if TYPE_CHECKING:
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


async def _held_at_provider(fx: WorkFixture, root: UUID, directory: Path) -> None:
    async with asyncio.timeout(70):
        while True:
            [row] = await asyncio.to_thread(_ledger, fx, root)
            assert row["status"] not in {"failed", "canceled", "rejected", "completed"}
            if row["run_id"] and any(
                entry["run"] == str(row["run_id"])
                and entry["kind"] == "r19_model_input"
                and entry["count"] == 1
                for entry in observed(directory)
            ):
                assert row["status"] == row["run_status"] == "running"
                return
            await asyncio.sleep(0.12)


def _stored(fx: WorkFixture, target: UUID) -> list[tuple[int, str, str]]:
    with _snapshot(fx) as db:
        return [
            (row["sequence_no"], row["placement"], row["body"])
            for row in db.execute(
                """SELECT sequence_no, placement, body FROM room_supplements
               WHERE room_id=%s AND assignment_id=%s ORDER BY sequence_no""",
                (fx.room_id, target),
            )
        ]


async def verify_queued_followup(fixture: WorkFixture, stack: TimelineStack) -> dict[str, Any]:
    from app.conversation_runs.site import ROOM_TEXT_CONTROL_JOB

    fx = await fixture.sibling_room()
    replica = replace(fx, api_base=stack.api_bases[1])
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    hold = directory / HOLD
    async with fx.client() as writer, replica.client() as other:
        hold.touch(mode=0o600, exist_ok=False)
        try:
            blocker = await accepted(
                post(
                    fx.room_id,
                    f"{PROBE_MARKERS[0]}. 문의 {PROBE_EMAILS[0]}",
                    fx.agent_a,
                ),
                writer,
            )
            busy = UUID(blocker["requestId"])
            await _held_at_provider(fx, busy, directory)
            posted = await accepted(
                post(
                    fx.room_id,
                    f"{PROBE_MARKERS[1]}. 문의 {PROBE_EMAILS[1]}",
                    fx.agent_a,
                ),
                writer,
            )
            root = UUID(posted["requestId"])
            [target] = [UUID(item) for item in posted["assignmentIds"]]
            command = Command(
                fx.room_id,
                uuid4(),
                {
                    "operation": "room_followup",
                    "assignmentId": str(target),
                    "text": f"{SUPPLEMENT}. 문의 {EMAILS[1]}",
                },
            )
            receipts = await asyncio.gather(accepted(command, writer), accepted(command, other))
            assert receipts[0] == receipts[1]
            assert receipts[0]["workStatus"] == "waiting"
            assert UUID(receipts[0]["assignmentId"]) == target
            conflict = replace(command, fields={**command.fields, "text": "Check the other annex."})
            require_status(await conflict.send(other), 409)
            [before] = await asyncio.to_thread(_ledger, fx, root)
            assert before["id"] == target
            assert before["status"] == "queued"
            assert before["run_id"] is None
            assert before["input_id"] is None
            assert before["run_count"] == 0
            [supplement] = await asyncio.to_thread(_stored, fx, target)
            assert supplement[:2] == (1, "queued")
            assert SUPPLEMENT in supplement[2]
            assert "[이메일]" in supplement[2]
        finally:
            hold.unlink(missing_ok=True)
        [first] = await _settled(fx, busy, 1)
        [row] = await _settled(fx, root, 1)
        assert first["run_id"] != row["run_id"]
        assert row["id"] == target
        assert row["is_current"]
        assert row["run_count"] == row["attempt_no"] == row["attempts"] == 1
        assert row["worker_instance_id"]
        assert row["job_type"] == ROOM_TEXT_CONTROL_JOB
        assert row["admission_inspection_status"] == "complete"
        assert "schift-v7-9d9bc145" in row["admission_detector_version"]
        [message] = row["input_payload"]["messages"]
        text = message["content"]
        assert text.index(PROBE_MARKERS[1]) < text.index(SUPPLEMENT)
        assert text.count("[이메일]") == 2
        entries = [e for e in observed(directory) if e["run"] == str(row["run_id"])]
        assert any(e["kind"] in {"model_generate", "model_stream"} for e in entries)
        for kind in ("r19_model_input", "r13_model_input"):
            assert {e["count"] for e in entries if e["kind"] == kind} == {2}
        assert not any(
            e["kind"] in {"r13_invalid_input", "r19_invalid_input", "r19_barrier_timeout"}
            for e in entries
        )
        assert await accepted(command, other) == receipts[0]
        await verify_room_storage(fx, raw_markers=(*PROBE_EMAILS, *EMAILS))
    return {
        "queued_before_native_input": True,
        "identical_receipts": 2,
        "conflict_status": 409,
        "supplements": 1,
        "worker_runs_for_queued_request": 1,
        "provider_observed_root_and_supplement": True,
        "redacted_fields_in_native_input": 2,
    }
