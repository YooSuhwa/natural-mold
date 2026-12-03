"""Exercise the real ask_user interrupt and its private, single-choice Room answer."""

# ruff: noqa: S101 -- assertions are the acceptance criteria.

from __future__ import annotations

from typing import TYPE_CHECKING

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.approvals.inbox import InboxError
from app.approvals.room_questions import select_room_question_option
from app.services.ag_ui_pending_checkpoint import decode_pending_checkpoint
from langchain_core.messages import ToolMessage
from work_approval import PHYSICAL, _admit, _observe, _rows

if TYPE_CHECKING:
    from work_fixtures import Role, WorkFixture


QUESTION = """
    SELECT w.id, w.run_id, w.status, w.resumed_run_id,
           w.answer_encrypted IS NULL AS cleared, a.status AS assignment, a.wait_reason,
           r.conversation_id, r.status AS physical,
           EXISTS (SELECT 1 FROM conversation_run_tool_receipts t
                   WHERE t.run_id = r.id AND t.tool_name = 'ask_user') AS external_receipt
    FROM room_requests q
    JOIN room_assignments a ON a.request_id = q.id AND a.is_current
    JOIN room_question_waits w ON w.assignment_id = a.id AND w.kind = 'question'
    JOIN conversation_runs r ON r.id = w.run_id AND r.conversation_id = w.conversation_id
    WHERE q.message_id = :message AND q.room_id = :room
"""


async def verify_question(fx: WorkFixture) -> dict:
    await fx.configure_script(fx.agent_b, "E2E_ASK_USER_FRUIT")
    message = await _admit(fx, fx.agent_b)
    (paused,) = await _observe(
        fx,
        QUESTION,
        message,
        "native ask_user question",
        lambda rows: len(rows) == 1 and rows[0]["wait_reason"] == "question",
    )
    assert (paused["status"], paused["assignment"], paused["physical"]) == (
        "pending",
        "waiting",
        "interrupted",
    )
    assert not paused["external_receipt"]
    saver = get_checkpointer()
    first = await run_checkpoint(
        paused["conversation_id"], paused["run_id"], saver=saver, tenant_id=fx.tenant_id
    )
    assert first is not None
    pending = decode_pending_checkpoint(first)
    assert pending is not None
    assert list(pending.native_kinds.values()) == ["ask_user"]
    decisions: tuple[tuple[Role, int, int], ...] = (
        ("manager", 1, 404),
        ("requester", -1, 422),
        ("requester", 1, 200),
        ("requester", 1, 409),
    )
    for role, index, status in decisions:
        async with fx.db(role) as db:
            result = 200
            try:
                await select_room_question_option(
                    db, paused["id"], actor=fx.actor(role), option_index=index
                )
            except InboxError as error:
                result = error.status
                await db.rollback()
            assert result == status
    parent, child = await _observe(
        fx,
        PHYSICAL,
        message,
        "completed native ask_user resume",
        lambda rows: len(rows) == 2 and rows[1]["observed_status"] == "completed",
    )
    (completed,) = await _rows(fx, QUESTION, message)
    assert completed["status"] == "resumed"
    assert completed["cleared"]
    assert child["parent_run_id"] == parent["run_id"] == paused["run_id"]
    assert child["command_cleared"]
    assert child["run_id"] == completed["resumed_run_id"]
    saved = await run_checkpoint(
        child["conversation_id"], child["run_id"], saver=saver, tenant_id=fx.tenant_id
    )
    assert saved is not None
    answers = [
        m.content
        for m in await checkpoint_messages(saver, saved)
        if isinstance(m, ToolMessage) and m.name == "ask_user"
    ]
    assert answers == ["grape"]
    return {
        "physical_resumes": 1,
        "verified_checkpoint_answers": len(answers),
        "manager_decision": 404,
        "duplicate_decision": 409,
    }
