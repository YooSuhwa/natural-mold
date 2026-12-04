"""R13: process an original requester's protected supplement through the native worker."""

# ruff: noqa: S101 -- these assertions define the acceptance gate.
from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, ROOM_CONTROL_VERSION
from app.conversation_runs.site import ROOM_TEXT_CONTROL_JOB
from timeline_followup_observer import EMAILS, ORIGINAL, SUPPLEMENT
from timeline_policy_commands import Command, accepted, post, require_status
from timeline_policy_storage import _snapshot, verify_room_storage
from timeline_policy_worker import observed

if TYPE_CHECKING:
    from collections.abc import Callable

    from psycopg.rows import DictRow
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


def _ledger(fx: WorkFixture, root: UUID) -> list[DictRow]:
    with _snapshot(fx) as db:
        return list(
            db.execute(
                """SELECT q.id AS root, q.auto_run_streak, q.run_count,
                      a.id, a.is_current, a.task_id, a.agent_id, a.attempt_no, a.status,
                      a.supplement_id,
                      l.run_id, l.turn_kind, d.input_id, i.input_payload,
                      i.admission_inspection_status, i.admission_detector_version,
                      r.worker_instance_id, r.status AS run_status, r.metadata_json AS run_metadata,
                      j.type AS job_type,
                      j.state AS job_state, j.attempts, z.id AS result_id
               FROM room_requests q JOIN room_assignments a ON a.request_id=q.id
               LEFT JOIN room_deliveries d ON d.assignment_id=a.id
               LEFT JOIN conversation_run_inputs i ON i.id=d.input_id
               LEFT JOIN room_assignment_runs l ON l.assignment_id=a.id
               LEFT JOIN conversation_runs r ON r.id=l.run_id
               LEFT JOIN jobs j ON j.resource_id=r.id::text AND j.type LIKE 'conversation.%%'
               LEFT JOIN room_assignment_results z ON z.run_id=r.id
               WHERE q.room_id=%s AND q.id=%s ORDER BY a.attempt_no""",
                (fx.room_id, root),
            )
        )


async def _settled(fx: WorkFixture, root: UUID, expected_count: int) -> list[DictRow]:
    async with asyncio.timeout(150):
        while True:
            rows = await asyncio.to_thread(_ledger, fx, root)
            assert len(rows) <= expected_count, "Unexpected additional Room attempt or run"
            assert all(
                row["status"] not in {"failed", "canceled", "rejected"}
                and row["run_status"] not in {"failed", "canceled", "stale"}
                for row in rows
            ), "The native Room attempt did not succeed"
            if len(rows) == expected_count and all(
                row["status"] == row["run_status"] == "completed"
                and row["job_state"] == "succeeded"
                and row["result_id"] is not None
                for row in rows
            ):
                return rows
            await asyncio.sleep(0.2)
    raise AssertionError("Protected follow-up worker did not settle")


def _assert_turns(rows: list[DictRow], parent_ids: tuple[UUID, UUID], directory: Path) -> None:
    assert [row["id"] for row in rows[:2]] == list(parent_ids)
    assert [row["attempt_no"] for row in rows] == [1, 2, 3]
    assert [row["turn_kind"] for row in rows] == ["requester", "automatic", "requester"]
    assert [row["is_current"] for row in rows] == [False, False, True]
    for column in ("root", "task_id", "agent_id"):
        assert len({row[column] for row in rows}) == 1
    for column in ("id", "run_id", "result_id", "input_id"):
        assert len({row[column] for row in rows}) == 3
    entries = observed(directory)
    for row, version in zip(rows, (1, 1, 2), strict=True):
        assert row["worker_instance_id"]
        assert row["attempts"] == 1
        assert row["job_type"] == ROOM_TEXT_CONTROL_JOB
        assert row["run_metadata"][ROOM_CONTROL_METADATA_KEY] == ROOM_CONTROL_VERSION
        assert row["admission_inspection_status"] == "complete"
        assert "schift-v7-9d9bc145" in row["admission_detector_version"]
        assert row["run_count"] == 3
        assert row["auto_run_streak"] == 0
        inbox = str(row["input_payload"])
        assert (ORIGINAL if version == 1 else SUPPLEMENT) in inbox
        assert "[이메일]" in inbox
        assert not any(address in inbox for address in EMAILS)
        trace = [entry for entry in entries if entry["run"] == str(row["run_id"])]
        calls = [e for e in trace if e["kind"] in {"model_generate", "model_stream"}]
        checks = [e for e in trace if e["kind"] == "r13_model_input"]
        assert calls
        assert len(calls) == len(checks)
        assert all(e["count"] == version for e in checks)
        assert not any(e["kind"] == "r13_invalid_input" for e in trace)


def _assert_supplement(
    fx: WorkFixture, rows: list[DictRow], command: Command, receipt_id: UUID
) -> None:
    initial, predecessor, successor = rows
    with _snapshot(fx) as db:
        [source] = db.execute(
            """SELECT s.*, r.command_id, r.actor_user_id, r.operation
               FROM room_supplements s JOIN room_command_receipts r ON r.id=s.receipt_id
               WHERE s.room_id=%s""",
            (fx.room_id,),
        )
        assert source["receipt_id"] == receipt_id
        assert source["command_id"] == command.request_id
        assert source["operation"] == "room_followup"
        assert source["requester_user_id"] == source["actor_user_id"] == fx.requester_id
        assert source["request_id"] == predecessor["root"]
        assert source["task_id"] == predecessor["task_id"]
        assert source["assignment_id"] == predecessor["id"]
        assert source["placement"] == "next_attempt"
        assert source["sequence_no"] == 1
        assert initial["supplement_id"] is None
        assert predecessor["supplement_id"] is None
        assert successor["supplement_id"] == source["id"]
        assert SUPPLEMENT in source["body"]
        assert "[이메일]" in source["body"]
        assert all(raw not in str(source) for raw in EMAILS)
        assert "schift-v7-9d9bc145" in source["detector_version"]
        assert len(source["body_digest"]) == 64
        [event] = db.execute(
            """SELECT audience,recipient_user_id,assignment_id FROM room_events
               WHERE room_id=%s AND kind='supplement.accepted'
                 AND origin_kind='command' AND origin_id=%s""",
            (fx.room_id, receipt_id),
        )
        assert event["audience"] == "requester"
        assert event["recipient_user_id"] == fx.requester_id
        assert event["assignment_id"] == predecessor["id"]


async def _verify_terminal(fixture: WorkFixture, stack: TimelineStack) -> dict[str, Any]:
    fx = await fixture.sibling_room()
    other = replace(fx, api_base=stack.api_bases[1])
    async with fx.client() as first, other.client() as second, fx.client("manager") as manager:
        origin = await accepted(
            post(fx.room_id, f"{ORIGINAL}. 문의 {EMAILS[0]}", fx.agent_a), first
        )
        root = UUID(origin["requestId"])
        [initial] = await _settled(fx, root, 1)
        assert initial["auto_run_streak"] == 0
        assert initial["is_current"]
        retry = Command(
            fx.room_id,
            uuid4(),
            {
                "operation": "room_retry",
                "assignmentId": str(initial["id"]),
                "messageId": origin["messageId"],
                "expectedVersion": 1,
            },
        )
        await accepted(retry, first)
        _, predecessor = await _settled(fx, root, 2)
        assert predecessor["auto_run_streak"] == 1
        assert predecessor["is_current"]
        command = Command(
            fx.room_id,
            uuid4(),
            {
                "operation": "room_followup",
                "assignmentId": str(predecessor["id"]),
                "text": f"{SUPPLEMENT}. 문의 {EMAILS[1]}",
            },
        )
        require_status(await command.send(manager), 404)
        stale = replace(command, fields={**command.fields, "assignmentId": str(initial["id"])})
        require_status(await stale.send(second), 409)
        receipts = await asyncio.gather(accepted(command, first), accepted(command, second))
        assert receipts[0] == receipts[1]
        receipt = receipts[0]
        assert receipt["requestId"] == str(root)
        assert receipt["workStatus"] == "applied"
        assert receipt["taskId"] == str(predecessor["task_id"])
        changed = replace(command, fields={**command.fields, "text": "A different supplement"})
        require_status(await changed.send(second), 409)
        rows = await _settled(fx, root, 3)
        assert receipt["assignmentId"] == str(rows[2]["id"])
        assert await accepted(command, first) == receipt
        rows = await asyncio.to_thread(_ledger, fx, root)
        _assert_turns(
            rows, (initial["id"], predecessor["id"]), Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
        )
        await asyncio.to_thread(_assert_supplement, fx, rows, command, UUID(receipt["receiptId"]))
        await verify_room_storage(fx, raw_markers=EMAILS)
    return {
        "policy": "enforce_redact_schift",
        "requests": 1,
        "tasks": 1,
        "physical_worker_runs": 3,
        "protected_provider_inputs_verified": 3,
        "turn_kinds": [row["turn_kind"] for row in rows],
        "auto_run_streak": [
            initial["auto_run_streak"],
            predecessor["auto_run_streak"],
            rows[-1]["auto_run_streak"],
        ],
        "terminal_followups": 1,
        "requester_only_origin_events": 1,
        "identical_receipt_replays": 2,
        "manager_status": 404,
        "stale_assignment_status": 409,
        "key_conflict_status": 409,
    }


async def verify_followup(
    fixture: WorkFixture,
    stack: TimelineStack,
    *,
    on_subcase: Callable[[str, object], None] | None = None,
) -> dict[str, Any]:
    from timeline_followup_running import verify_running_followup
    from timeline_queued_followup import verify_queued_followup

    subcases = (
        ("r13_terminal", _verify_terminal),
        ("r13_queued", verify_queued_followup),
        ("r13_active", verify_running_followup),
    )
    results = {}
    for name, probe in subcases:
        results[name] = await probe(fixture, stack)
        if on_subcase is not None:
            on_subcase(name, results[name])
    return {
        **results["r13_terminal"],
        "queued_while_lane_busy": results["r13_queued"],
        "active_same_run": results["r13_active"],
    }
