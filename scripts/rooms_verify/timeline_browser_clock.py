"""Check two native clock decisions from the approval inbox and the Room timeline."""

# ruff: noqa: S101 -- assertions define the acceptance contract.
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from ag_ui_acceptance.processes import command
from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.e2e_scripted_model import (
    HITL_REJECTED_ACK_CONTENT,
    ROOM_CLOCK_APPROVAL_FINAL,
)
from app.models.conversation_run import ConversationRunToolReceipt
from langchain_core.messages import AIMessage
from sqlalchemy import select
from timeline_client import post
from timeline_clock_agent import create_clock_agent
from work_approval import PAUSED, PHYSICAL, _observe, _rows, _wait

if TYPE_CHECKING:
    from timeline_browser import BrowserStack
    from timeline_browser_server import BrowserServer
    from work_fixtures import WorkFixture


async def _new_wait(
    sibling: WorkFixture,
    agent: UUID,
) -> tuple[UUID, dict[str, Any]]:
    async with sibling.client() as requester:
        sent = await post(
            requester, sibling.room_id, "E2E_ROOM_CLOCK_APPROVAL", recipient_ids=(agent,)
        )
    message = UUID(sent["messageId"])
    wait = await _wait(sibling, message, agent)
    assert sent["assignmentIds"] == [str(wait["assignment"])]
    return message, wait


def _browser_wait(room: UUID, message: UUID, wait: dict[str, Any]) -> dict:
    return {
        "room_id": str(room),
        "message_id": str(message),
        "assignment_id": str(wait["assignment"]),
        "approval_id": str(wait["approval"]),
        "private_ids": [str(wait[k]) for k in ("run_id", "conversation_id", "interrupt_id")],
    }


async def _checked_continuation(
    sibling: WorkFixture,
    message: UUID,
    wait: dict[str, Any],
    status: Literal["approved", "rejected"],
) -> None:
    parent, child = await _observe(
        sibling,
        PHYSICAL,
        message,
        "a single physical clock continuation after the browser decision",
        lambda rows: len(rows) == 2 and rows[1]["observed_status"] == "completed",
    )
    (decision,) = await _rows(sibling, PAUSED, message)
    assert decision["approval"] == wait["approval"]
    assert decision["decider_user_id"] == sibling.requester_id
    assert decision["decision_no"] == 1
    assert decision["status"] == status
    assert decision["channel"] == "inbox"
    assert wait["run_id"] == parent["run_id"] == child["parent_run_id"]
    assert child["run_id"] == decision["resumed_run_id"]
    assert child["input_source"] == "resume"
    assert parent["assignment"] == child["assignment"] == wait["assignment"]
    assert parent["status"] == "interrupted"
    assert child["status"] == "completed"
    assert child["command_cleared"]
    assert child["worker_instance_id"]
    assert child["completed_at"]
    async with sibling.db() as db:
        receipts = (
            await db.execute(
                select(
                    ConversationRunToolReceipt.run_id,
                    ConversationRunToolReceipt.tool_name,
                    ConversationRunToolReceipt.status,
                ).where(ConversationRunToolReceipt.run_id.in_([parent["run_id"], child["run_id"]]))
            )
        ).all()
    expected = [(child["run_id"], "current_datetime", "completed")] if status == "approved" else []
    assert receipts == expected
    saver = get_checkpointer()
    saved = await run_checkpoint(
        child["conversation_id"], child["run_id"], saver=saver, tenant_id=sibling.tenant_id
    )
    assert saved is not None
    messages = await checkpoint_messages(saver, saved)
    closing_text = ROOM_CLOCK_APPROVAL_FINAL if status == "approved" else HITL_REJECTED_ACK_CONTENT
    assert isinstance(messages[-1], AIMessage)
    assert messages[-1].content == closing_text


async def verify_browser_approval(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict[str, int]:
    sibling = await fixture.sibling_room()
    agent = await create_clock_agent(sibling)
    inbox_message, inbox = await _new_wait(sibling, agent)
    inline_message, inline = await _new_wait(sibling, agent)
    assert inbox_message != inline_message
    for key in ("approval", "assignment", "task_id", "run_id", "conversation_id"):
        assert inbox[key] != inline[key]
    for message in (inbox_message, inline_message):
        (paused,) = await _rows(sibling, PAUSED, message)
        assert paused["status"] == "pending"
        assert paused["decision_no"] == 0

    with tempfile.TemporaryDirectory(dir=server.logs, prefix="clock-browser-") as private:
        inbox_exchange = Path(private) / "inbox.json"
        exchange = Path(private) / "results.json"
        state = {
            "app_url": server.origin,
            "api_url": stack.api_bases[0],
            "second_api_url": stack.api_bases[1],
            "org_id": str(sibling.org_id),
            **_browser_wait(sibling.room_id, inbox_message, inbox),
            "inline": _browser_wait(sibling.room_id, inline_message, inline),
            "exchange": str(exchange),
            "inbox_exchange": str(inbox_exchange),
            **sibling.identities.accounts,
        }
        with tempfile.NamedTemporaryFile(mode="w", dir=private) as config:
            json.dump(state, config)
            config.flush()
            try:
                await asyncio.to_thread(
                    command,
                    "clock-approval-browser",
                    ["node", str(Path(__file__).with_suffix(".mjs")), config.name],
                    server.web,
                    server.env,
                    server.logs,
                    timeout=300,
                )
            finally:
                # Retain the verified inbox decision if the subsequent inline journey fails.
                if inbox_exchange.exists():
                    inbox_browser = json.loads(inbox_exchange.read_bytes())
                    await _checked_continuation(sibling, inbox_message, inbox, "approved")
                    inbox_evidence = {
                        **inbox_browser,
                        "decisions": 1,
                        "resumed_runs": 1,
                        "approved_clock_calls": 1,
                    }
                    (folder / "clock-inbox-browser.json").write_text(
                        json.dumps(inbox_evidence, indent=2) + "\n"
                    )
        browser = json.loads(exchange.read_bytes())
    await _checked_continuation(sibling, inline_message, inline, "rejected")
    evidence = {
        **browser,
        "concurrent_pending": 2,
        "decisions": 2,
        "resumed_runs": 2,
        "approved_clock_calls": 1,
        "rejected_clock_calls": 0,
    }
    (folder / "clock-approval-browser.json").write_text(json.dumps(evidence, indent=2) + "\n")
    return evidence
