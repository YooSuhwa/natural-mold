"""S14: answer one live, private Room question through its published command surface."""

# ruff: noqa: S101 -- assertions define acceptance of the native worker and API.
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.e2e_scripted_model import ASK_USER_VARIANTS
from app.agent_runtime.run_error_codes import (
    DENIAL_RUN_ERROR_CODES,
    ROOM_BUDGET_RUN_CODES,
)
from app.conversation_gate.decisions import GateReason
from app.conversation_runs.site import ROOM_JOBS, ROOM_TEXT_CONTROL_JOB
from app.services.ag_ui_pending_checkpoint import decode_pending_checkpoint
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import TypeAdapter
from sqlalchemy import text
from timeline_policy_commands import Command, accepted, post, require_status
from timeline_policy_config import company_policies
from timeline_policy_reads import _page
from work_approval import PHYSICAL, _observe, _rows
from work_approval_question import QUESTION

if TYPE_CHECKING:
    from collections.abc import Coroutine

    import httpx
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


ASK_MARKER = "E2E_ASK_USER_TEXT"
OPTION_MARKER = "E2E_ASK_USER_ROOM_OPTION"

_WORKER_STATES = """
    SELECT r.status AS physical, r.error_code AS run_code, j.type AS job_type,
           j.state AS job_state, j.error_code AS job_code
    FROM room_requests q
    JOIN room_assignments a ON a.request_id = q.id AND a.room_id = q.room_id
    JOIN room_assignment_runs l ON l.assignment_id = a.id
    JOIN conversation_runs r ON r.id = l.run_id AND r.conversation_id = l.conversation_id
    LEFT JOIN jobs j ON j.resource_id = CAST(r.id AS text)
        AND j.tenant_id = r.tenant_id AND j.org_id = r.org_id
    WHERE q.message_id = :message AND q.room_id = :room
    ORDER BY r.created_at, r.id
"""
_CODES = (
    frozenset(GateReason)
    | set(DENIAL_RUN_ERROR_CODES.values())
    | ROOM_BUDGET_RUN_CODES
    | {
        "authority_revoked",
        "queue_binding_invalid",
        "queue_rehydrate_failed",
        "queue_resource_context_unavailable",
        "run_command_unavailable",
        "run_not_started",
        "runtime_error",
        "stream_error",
        "worker_shutdown",
        "worker_stopping",
    }
)
_STATES = {
    "pending",
    "running",
    "queued",
    "canceling",
    "interrupted",
    "completed",
    "succeeded",
    "failed",
    "canceled",
    "stale",
}


class ProtectedRoomWorkerFailure(AssertionError):
    """Body-free terminal states suitable for the persisted acceptance receipt."""

    def __init__(self, stage: str, states: list[dict[str, str | None]]) -> None:
        self.worker_states = states
        super().__init__(f"{stage}: {states}")


async def observe_protected_worker[T](
    fx: WorkFixture,
    message: UUID,
    expected_runs: int,
    observation: Coroutine[Any, Any, T],
) -> T:
    """Keep the actual claimed job version and a body-free reason even on early failure."""
    task = asyncio.create_task(observation)
    try:
        while True:
            await asyncio.wait((task,), timeout=1)
            rows = await _rows(fx, _WORKER_STATES, message)
            states = [
                {
                    key: value if value is None or value in allowed else "other"
                    for key, value, allowed in (
                        ("physical", row["physical"], _STATES),
                        ("job", row["job_type"], ROOM_JOBS),
                        ("state", row["job_state"], _STATES),
                        ("run_code", row["run_code"], _CODES),
                        ("job_code", row["job_code"], _CODES),
                    )
                }
                for row in rows
            ]
            if any(
                row["physical"] in {"failed", "stale", "canceled"}
                or row["job"] not in {None, ROOM_TEXT_CONTROL_JOB}
                for row in states
            ):
                raise ProtectedRoomWorkerFailure(
                    "Protected Room worker stopped before its wait or resume", states
                )
            if task.done():
                result = await task
                if len(states) != expected_runs or any(
                    row["job"] != ROOM_TEXT_CONTROL_JOB for row in states
                ):
                    raise ProtectedRoomWorkerFailure(
                        "Unexpected protected Room physical job versions", states
                    )
                return result
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def awaited_question(
    fx: WorkFixture,
    message: UUID,
    requester: httpx.AsyncClient,
    assignment_id: UUID,
    *,
    marker: str = ASK_MARKER,
) -> tuple[dict, dict]:
    """Correlate the live requester-only card with its native interrupted checkpoint."""
    (paused,) = await observe_protected_worker(
        fx,
        message,
        1,
        _observe(
            fx,
            QUESTION,
            message,
            "the protected ask_user wait",
            lambda rows: len(rows) == 1 and rows[0]["wait_reason"] == "question",
        ),
    )
    assert (paused["status"], paused["assignment"], paused["physical"]) == (
        "pending",
        "waiting",
        "interrupted",
    )
    assert not paused["external_receipt"]
    saver = get_checkpointer()
    saved = await run_checkpoint(
        paused["conversation_id"], paused["run_id"], saver=saver, tenant_id=fx.tenant_id
    )
    assert saved is not None
    pending = decode_pending_checkpoint(saved)
    assert pending is not None
    assert list(pending.native_kinds.values()) == ["ask_user"]
    expected = ASK_USER_VARIANTS[marker]["args"]
    (slot,) = pending.native_kinds
    assert pending.native_prompt_values[slot] == {"type": "ask_user", **expected}

    async with asyncio.timeout(30):
        while True:
            page = await _page(requester, fx.room_id, assignment_id)
            matches = [
                item
                for item in page["items"]
                if item.get("id") == str(paused["id"])
                and item["kind"] == "wait"
                and item.get("status") == "pending"
            ]
            if matches:
                (item,) = matches
                assert item["assignmentId"] == str(assignment_id)
                answer = item["answer"]
                assert answer["prompt"] == expected["question"]
                if "options" in expected:
                    assert answer["kind"] == "option"
                    assert answer["options"] == [
                        {"index": i, "label": label} for i, label in enumerate(expected["options"])
                    ]
                    assert set(answer) == {"kind", "prompt", "options", "answerToken"}
                else:
                    assert answer["kind"] == "text"
                    assert set(answer) == {"kind", "prompt", "answerToken"}
                assert len(bytes.fromhex(answer["answerToken"])) == 32
                return paused, item
            await asyncio.sleep(0.15)


async def verify_resumption(
    fx: WorkFixture, message: UUID, wait: dict, answer: str, *, marker: str = ASK_MARKER
) -> dict[str, Any]:
    parent, child = await observe_protected_worker(
        fx,
        message,
        2,
        _observe(
            fx,
            PHYSICAL,
            message,
            "one completed protected question resume",
            lambda rows: len(rows) == 2 and rows[1]["observed_status"] == "completed",
        ),
    )
    (completed,) = await _rows(fx, QUESTION, message)
    assert completed["status"] == "resumed"
    assert completed["cleared"]
    assert parent["assignment"] == child["assignment"]
    assert parent["message_id"] == child["message_id"] == message
    assert completed["resumed_run_id"] == child["run_id"]
    assert child["parent_run_id"] == parent["run_id"] == wait["run_id"]
    assert child["input_source"] == child["source"] == "resume"
    assert child["command_cleared"]
    assert child["worker_instance_id"]
    assert child["completed_at"]
    saver = get_checkpointer()
    saved = await run_checkpoint(
        child["conversation_id"], child["run_id"], saver=saver, tenant_id=fx.tenant_id
    )
    assert saved is not None
    messages = await checkpoint_messages(saver, saved)
    answered = [m.content for m in messages if isinstance(m, ToolMessage) and m.name == "ask_user"]
    assert answered == [answer]
    assert any(
        isinstance(m, AIMessage) and m.content == ASK_USER_VARIANTS[marker]["final"]
        for m in messages
    )
    return {
        "physical_parents": 1,
        "physical_resumes": 1,
        "native_tool_answers": 1,
        "scripted_model_completed_after_answer": True,
        "encrypted_decision_cleared": True,
    }


def _no_private(value: object, secrets: tuple[str, ...]) -> None:
    body = json.dumps(value, ensure_ascii=False)
    if any(secret in body for secret in secrets):
        raise AssertionError("A room response exposed the private question or decision")


def _check_service_logs(directory: Path, secrets: tuple[str, ...]) -> int:
    # Scan line-by-line without retaining or printing unrelated request logs.
    replicas = list(directory.glob("replica-*.log"))
    workers = list(directory.glob("*-worker.log"))
    if len(replicas) < 2 or not workers:
        raise AssertionError("Both API replica logs and the worker log are required")
    files = [*replicas, *workers]
    needles = tuple(value.encode() for value in secrets)
    for file in files:
        with file.open("rb") as stream:
            if any(any(needle in line for needle in needles) for line in stream):
                raise AssertionError("A service log retained a private Room decision")
    return len(files)


async def verify_answer(
    fixture: WorkFixture, stack: TimelineStack, *, marker: str = ASK_MARKER
) -> dict:
    """Use distinct real login sessions and both API replicas on a fresh room."""
    fx = await fixture.sibling_room()
    replica = replace(fx, api_base=stack.api_bases[1])
    options = TypeAdapter(list[str]).validate_python(
        ASK_USER_VARIANTS[marker]["args"].get("options", []), strict=True
    )
    private_answer = options[1] if options else "Private answer " + uuid4().hex
    answer = (
        {"kind": "option", "optionIndex": 1}
        if options
        else {"kind": "text", "text": private_answer}
    )
    changed_answer = (
        {"kind": "option", "optionIndex": 0}
        if options
        else {"kind": "text", "text": "Changed answer"}
    )
    async with (
        company_policies(fx) as policies,
        fx.client() as first,
        replica.client() as second,
        fx.client("manager") as manager,
        replica.client("outsider") as outsider,
    ):
        await policies.publish("off")
        posted = await accepted(post(fx.room_id, marker, fx.agent_b), first)
        message = UUID(posted["messageId"])
        (assignment_ref,) = posted["assignmentIds"]
        assignment = UUID(assignment_ref)
        wait, item = await awaited_question(fx, message, first, assignment, marker=marker)
        token = item["answer"]["answerToken"]
        prompt = item["answer"]["prompt"]
        assert isinstance(token, str)
        assert isinstance(prompt, str)
        sensitive: tuple[str, ...] = (private_answer, token, prompt, *options)
        _no_private(await _page(manager, fx.room_id), sensitive)
        _no_private(await _page(first, fx.room_id), sensitive)
        for other in (manager, outsider):
            details = await other.get(f"/api/rooms/{fx.room_id}/assignments/{assignment}/snapshot")
            require_status(details, 404)
            _no_private(details.json(), sensitive)
        decision = Command(
            fx.room_id,
            uuid4(),
            {
                "operation": "room_answer",
                "assignmentId": assignment_ref,
                "waitId": str(wait["id"]),
                "answerToken": token,
                "answer": answer,
            },
        )
        for other in (manager, outsider):
            denied = await decision.send(other)
            require_status(denied, 404)
            _no_private(denied.json(), sensitive)
        a, b = await asyncio.gather(decision.send(first), decision.send(second))
        receipt = decision.receipt(a)
        assert receipt == decision.receipt(b)
        _no_private(receipt, sensitive)
        changed = replace(
            decision,
            fields={**decision.fields, "answer": changed_answer},
        )
        require_status(await changed.send(second), 409)
        require_status(await replace(decision, request_id=uuid4()).send(second), 409)
        resumed = await verify_resumption(fx, message, wait, private_answer, marker=marker)
        assert await accepted(decision, first) == receipt
        async with fx.db() as db:
            receipts = await db.scalar(
                text("""
                SELECT count(*) FROM room_command_receipts
                WHERE room_id = :room AND operation = 'room_answer'
            """),
                {"room": fx.room_id},
            )
        assert receipts == 1
        _no_private(await _page(manager, fx.room_id), sensitive)
        logs_checked = await asyncio.to_thread(_check_service_logs, stack.logs, sensitive)
        return {
            **resumed,
            "policy": "off",
            "answer_kind": answer["kind"],
            "offered_choices": len(options),
            "same_key_statuses": [a.status_code, b.status_code],
            "same_key_changed_decision": 409,
            "distinct_key_repeated_decision": 409,
            "decision_receipts": receipts,
            "manager_decision": 404,
            "outsider_decision": 404,
            "requester_question_tokens_in_public_snapshot": 0,
            "api_and_worker_logs_checked": logs_checked,
        }
