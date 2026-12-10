"""Verify that only the approved clock continuation receives the requester's held text."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.feature_settings import (
    CHAT_STEER,
    FEATURES_KEY,
    effective_setting,
    with_feature,
)
from app.models.organization import Organization, Tenant
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from timeline_client import command, command_input
from work_approval import _rows
from work_fixture_seed import _isolated_admin

if TYPE_CHECKING:
    import httpx
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


@asynccontextmanager
async def clock_steer_enabled(fx: WorkFixture) -> AsyncIterator[None]:
    """Enable steer before the parent captures its features and restore both fixture settings."""
    engine = create_async_engine(_isolated_admin(fx.api_base))
    sessions = async_sessionmaker(engine)
    layers = [(Tenant, fx.tenant_id), (Organization, fx.org_id)]
    previous: list[bool | None] = []
    try:
        async with sessions.begin() as db:
            for model, ident in layers:
                row = (
                    await db.scalars(select(model).where(model.id == ident).with_for_update())
                ).one()
                features = (row.settings or {}).get(FEATURES_KEY, {})
                value = features.get(CHAT_STEER)
                if value is not None and type(value) is not bool:
                    raise AssertionError("Unexpected fixture steer setting")
                previous.append(value)
                row.settings = with_feature(row.settings, CHAT_STEER, True)
        try:
            async with fx.db() as db:
                if (
                    await effective_setting(db, CHAT_STEER, fx.actor("requester"))
                ).value is not True:
                    raise AssertionError("The requester cannot use steer in the clock trial")
            yield
        finally:
            async with sessions.begin() as db:
                for (model, ident), value in zip(layers, previous, strict=True):
                    row = (
                        await db.scalars(select(model).where(model.id == ident).with_for_update())
                    ).one()
                    row.settings = with_feature(row.settings, CHAT_STEER, value)
    finally:
        await engine.dispose()


@dataclass(frozen=True, slots=True)
class HeldClock:
    message: UUID
    assignment: UUID
    parent: UUID
    conversation: UUID
    approval: UUID
    receipt: UUID
    streak: int


_STATE = """
    SELECT q.auto_run_streak, q.run_count, a.id AS assignment, a.task_id,
           a.status AS assignment_status, r.id AS parent, link.input_id AS parent_input,
           r.conversation_id, c.active_branch_checkpoint_id AS branch_checkpoint_id,
           p.id AS approval, p.status AS decision, p.resumed_run_id,
           (SELECT count(*) FROM room_assignments other WHERE other.request_id=q.id) AS attempts,
           (SELECT count(*) FROM room_assignment_runs l WHERE l.request_id=q.id) AS runs,
           (SELECT count(*) FROM token_usages u WHERE u.room_request_id=q.id) AS usage_rows,
           (SELECT coalesce(sum(u.total_tokens), 0) FROM token_usages u
              WHERE u.room_request_id=q.id) AS tokens,
           (SELECT count(*) FROM conversation_run_tool_receipts tool
              JOIN room_assignment_runs l ON l.run_id=tool.run_id
              WHERE l.request_id=q.id AND tool.tool_name='current_datetime'
                AND tool.status='completed') AS tools
      FROM room_requests q
      JOIN room_assignments a ON a.request_id=q.id
      JOIN room_assignment_runs link ON link.assignment_id=a.id
      JOIN conversation_runs r ON r.id=link.run_id
      JOIN conversations c ON c.id=r.conversation_id
      JOIN approval_requests p ON p.room_assignment_id=a.id AND p.run_id=r.id
     WHERE q.message_id=:message AND q.room_id=:room
"""

_SUPPLEMENTS = """
    SELECT s.id, s.assignment_id, s.source_run_id, s.source_input_id,
           s.placement, s.delivery_run_id, s.dispatched_run_id, s.dispatched_model_call_id,
           s.dispatched_at, s.review_required_at, s.branch_checkpoint_id, s.interrupt_set_digest,
           s.requester_user_id, s.receipt_id
      FROM room_supplements s JOIN room_requests q ON q.id=s.request_id
     WHERE q.message_id=:message AND s.room_id=:room
"""


async def verify_pending(
    fx: WorkFixture,
    stack: TimelineStack,
    requester: httpx.AsyncClient,
    message_id: UUID,
    assignment_id: UUID,
    paused: dict[str, Any],
) -> HeldClock:
    from app.agent_runtime.e2e_scripted_model import ROOM_CLOCK_HELD_MARKER

    (before,) = await _rows(fx, _STATE, message_id)
    if (
        before["assignment"] != assignment_id
        or before["parent"] != paused["run_id"]
        or before["approval"] != paused["approval"]
        or before["decision"] != "pending"
        or before["resumed_run_id"] is not None
        or (before["attempts"], before["runs"], before["run_count"], before["tools"])
        != (1, 1, 1, 0)
    ):
        raise AssertionError("Expected a genuine undecided tool approval on exactly one run")

    payload = command_input(
        fx.room_id,
        "room_followup",
        uuid4(),
        assignmentId=str(assignment_id),
        text=ROOM_CLOCK_HELD_MARKER,
    )
    receipt, _ = await command(requester, fx.room_id, payload)
    peer = replace(fx, api_base=stack.api_bases[0])
    async with peer.client("requester") as other:
        repeated, _ = await command(other, fx.room_id, payload)
    if (
        receipt != repeated
        or receipt.get("workStatus") != "held"
        or receipt["assignmentId"] != str(assignment_id)
    ):
        raise AssertionError("Replica retry did not reproduce the held receipt")
    if (await _rows(fx, _STATE, message_id)) != [before]:
        raise AssertionError("The held instruction changed the approval, run, tool or budget")
    (s,) = await _rows(fx, _SUPPLEMENTS, message_id)
    if (
        (s["requester_user_id"], s["assignment_id"], s["source_run_id"], s["source_input_id"])
        != (fx.requester_id, assignment_id, before["parent"], before["parent_input"])
        or s["receipt_id"] != UUID(receipt["receiptId"])
        or s["placement"] != "held"
        or s["branch_checkpoint_id"] != before["branch_checkpoint_id"]
        or not isinstance(s["interrupt_set_digest"], str)
        or len(s["interrupt_set_digest"]) != 64
        or any(
            s[key] is not None
            for key in (
                "delivery_run_id",
                "dispatched_run_id",
                "dispatched_model_call_id",
                "dispatched_at",
                "review_required_at",
            )
        )
    ):
        raise AssertionError("The held source must be pinned and unconsumed before approval")
    return HeldClock(
        message_id,
        assignment_id,
        before["parent"],
        before["conversation_id"],
        before["approval"],
        s["receipt_id"],
        before["auto_run_streak"],
    )


async def verify_applied(
    fx: WorkFixture, stack: TimelineStack, handle: HeldClock, resumed_run_id: UUID
) -> dict[str, int]:
    from app.agent_runtime.e2e_scripted_model import ROOM_CLOCK_HELD_FINAL

    (state,) = await _rows(fx, _STATE, handle.message)
    (supplement,) = await _rows(fx, _SUPPLEMENTS, handle.message)
    if (
        (
            state["approval"],
            state["assignment"],
            state["parent"],
            state["decision"],
            state["resumed_run_id"],
        )
        != (handle.approval, handle.assignment, handle.parent, "approved", resumed_run_id)
        or (
            state["attempts"],
            state["runs"],
            state["run_count"],
            state["tools"],
            state["auto_run_streak"],
        )
        != (1, 2, 2, 1, handle.streak)
        or (
            supplement["receipt_id"],
            supplement["source_run_id"],
            supplement["delivery_run_id"],
            supplement["dispatched_run_id"],
        )
        != (handle.receipt, handle.parent, resumed_run_id, resumed_run_id)
        or not supplement["dispatched_model_call_id"]
        or supplement["dispatched_at"] is None
        or supplement["review_required_at"] is not None
    ):
        raise AssertionError("The approved continuation must consume its own held receipt once")

    saver = get_checkpointer()
    saved = await run_checkpoint(
        handle.conversation, resumed_run_id, saver=saver, tenant_id=fx.tenant_id
    )
    if saved is None:
        raise AssertionError("No committed checkpoint for the approved clock continuation")
    messages = await checkpoint_messages(saver, saved)
    complete = [
        m for m in messages if isinstance(m, AIMessage) and m.content == ROOM_CLOCK_HELD_FINAL
    ]
    tools = [m for m in messages if isinstance(m, ToolMessage) and m.name == "current_datetime"]
    if (
        len(complete) != 1
        or len(tools) != 1
        or tools[0].status != "success"
        or messages[-1] != complete[0]
    ):
        raise AssertionError(
            "Clock provider did not observe the held human instruction after its tool result"
        )
    return {
        "held_receipts": 1,
        "held_command_replays": 1,
        "usage_rows_added_before_approval": 0,
        "tokens_charged_by_held_command": 0,
        "runs_before_approval": 1,
        "tool_completions_before_approval": 0,
        "approved_clock_tool_completions": 1,
        "held_provider_inputs_verified": 1,
        "additional_assignments": 0,
        "streak_change": 0,
    }
