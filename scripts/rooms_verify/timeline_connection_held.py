"""Prove held input delivery or review against the actual connection continuation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.e2e_room_connection_script import (
    ROOM_CONNECTION_FINAL,
    ROOM_CONNECTION_HELD_MARKER,
    ROOM_CONNECTION_SKIPPED_HELD_FINAL,
)
from langchain_core.messages import AIMessage, ToolMessage
from timeline_client import command, command_input
from timeline_clock_followup import _SUPPLEMENTS
from work_approval import _observe, _rows

if TYPE_CHECKING:
    import httpx
    from work_fixtures import WorkFixture

Decision = Literal["skip", "cancel", "retry"]

_LEDGER = """
 SELECT q.run_count, q.auto_run_streak,
        (SELECT count(*) FROM room_assignments a WHERE a.request_id=q.id) AS attempts,
        (SELECT count(*) FROM room_assignment_runs l WHERE l.request_id=q.id) AS physical,
        (SELECT count(*) FROM approval_requests p JOIN room_assignments a
           ON a.id=p.room_assignment_id WHERE a.request_id=q.id) AS approvals,
        (SELECT count(*) FROM conversation_run_tool_receipts t
           JOIN room_assignment_runs l ON l.run_id=t.run_id WHERE l.request_id=q.id AND
           t.tool_name='naver_search_news' AND t.status='completed') AS tool_calls,
        (SELECT count(*) FROM token_usages u WHERE u.room_request_id=q.id) AS charges,
        (SELECT coalesce(sum(u.total_tokens),0) FROM token_usages u
           WHERE u.room_request_id=q.id) AS tokens
   FROM room_requests q WHERE q.room_id=:room AND q.message_id=:message
"""

_REVIEWS = """
    SELECT e.origin_id, e.recipient_user_id, e.audience, e.status
      FROM room_requests q JOIN room_events e ON e.room_id=q.room_id AND e.request_id=q.id
     WHERE q.room_id=:room AND q.message_id=:message AND e.kind='supplement.review_required'
"""


async def hold_instruction(
    fx: WorkFixture,
    requester: httpx.AsyncClient,
    other: httpx.AsyncClient,
    message: UUID,
    assignment: UUID,
    parent: dict[str, Any],
) -> tuple[UUID, int]:
    (before,) = await _rows(fx, _LEDGER, message)
    if tuple(
        before[key] for key in ("attempts", "physical", "run_count", "approvals", "tool_calls")
    ) != (1, 1, 1, 0, 0):
        raise AssertionError(
            "The native connection interrupt must precede the tool and its approval"
        )
    payload = command_input(
        fx.room_id,
        "room_followup",
        uuid4(),
        assignmentId=str(assignment),
        text=ROOM_CONNECTION_HELD_MARKER,
    )
    receipt, _ = await command(requester, fx.room_id, payload)
    duplicate, _ = await command(other, fx.room_id, payload)
    if (
        receipt != duplicate
        or receipt.get("workStatus") != "held"
        or receipt["assignmentId"] != str(assignment)
    ):
        raise AssertionError("Two replicas must reproduce the same held connection receipt")
    if [before] != await _rows(fx, _LEDGER, message):
        raise AssertionError("The held request changed run, approval, tool or usage totals")
    (s,) = await _rows(fx, _SUPPLEMENTS, message)
    receipt_id = UUID(receipt["receiptId"])
    if (
        (
            s["requester_user_id"],
            s["receipt_id"],
            s["source_run_id"],
            s["source_input_id"],
            s["assignment_id"],
            s["placement"],
        )
        != (fx.requester_id, receipt_id, parent["run_id"], parent["input_id"], assignment, "held")
        or len(s["interrupt_set_digest"] or "") != 64
        or any(
            s[key] is not None
            for key in (
                "delivery_run_id",
                "dispatched_model_call_id",
                "dispatched_at",
                "dispatched_run_id",
                "review_required_at",
            )
        )
    ):
        raise AssertionError("The held receipt must be unconsumed and pinned to its worker input")
    return receipt_id, before["auto_run_streak"]


async def verify_held_result(
    fx: WorkFixture,
    message: UUID,
    decision: Decision,
    receipt: UUID,
    child: dict[str, Any],
    terminal: dict[str, Any],
    streak: int,
) -> UUID:
    (s,) = await _observe(
        fx,
        _SUPPLEMENTS,
        message,
        "held model dispatch or requester review",
        lambda rows: (
            len(rows) == 1
            and (rows[0]["dispatched_at"] or rows[0]["review_required_at"]) is not None
        ),
    )
    if s["receipt_id"] != receipt or s["source_run_id"] != child["parent_run_id"]:
        raise AssertionError("The disposition must belong to the original connection wait")
    if decision == "skip":
        if not (
            s["delivery_run_id"] == s["dispatched_run_id"] == child["run_id"]
            and s["dispatched_model_call_id"]
            and s["dispatched_at"]
            and not s["review_required_at"]
        ):
            raise AssertionError("Skipped connection did not dispatch to its own next model call")
    else:
        if not s["review_required_at"] or any(
            s[key] is not None
            for key in ("dispatched_run_id", "dispatched_model_call_id", "dispatched_at")
        ):
            raise AssertionError(
                "Undelivered connection note must return to the requester for review"
            )
        expected_child = child["run_id"] if decision == "retry" else None
        if s["delivery_run_id"] != expected_child:
            raise AssertionError("Undelivered connection note reached another continuation")
        (review,) = await _observe(
            fx, _REVIEWS, message, "requester-only instruction review", lambda rows: bool(rows)
        )
        if (
            review["origin_id"],
            review["recipient_user_id"],
            review["audience"],
            review["status"],
        ) != (s["id"], fx.requester_id, "requester", "needs_review"):
            raise AssertionError("The native wait must return the exact held note to its requester")
    (ledger,) = await _rows(fx, _LEDGER, message)
    size = 3 if decision == "retry" else 2
    approvals = int(decision == "retry")
    if tuple(
        ledger[key]
        for key in (
            "attempts",
            "physical",
            "run_count",
            "approvals",
            "tool_calls",
            "auto_run_streak",
        )
    ) != (1, size, size, approvals, approvals, streak):
        raise AssertionError("Resumes must share the original request and physical budget")
    saver = get_checkpointer()
    saved = await run_checkpoint(
        terminal["conversation_id"], terminal["run_id"], saver=saver, tenant_id=fx.tenant_id
    )
    if saved is None:
        raise AssertionError("No committed checkpoint for the connection continuation")
    messages = await checkpoint_messages(saver, saved)
    calls = [call for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]
    tools = [m for m in messages if isinstance(m, ToolMessage)]
    if (
        (len(calls), len(tools)) != (1, 1)
        or calls[0]["name"] != "naver_search_news"
        or tools[0].tool_call_id != calls[0].get("id")
        or tools[0].name != "naver_search_news"
    ):
        raise AssertionError(
            "Connection continuation must keep the one original tool call and result"
        )
    after = [m for m in messages[messages.index(tools[0]) + 1 :] if isinstance(m, AIMessage)]
    if decision == "cancel":
        expected_error = (
            "[Connection Guard] naver_search_news: cancelled: the run was cancelled by the user"
        )
        if (
            (tools[0].status, tools[0].content) != ("error", expected_error)
            or after
            or messages[-1] != tools[0]
        ):
            raise AssertionError("Cancelling a connection must end before another model call")
    else:
        final = ROOM_CONNECTION_SKIPPED_HELD_FINAL if decision == "skip" else ROOM_CONNECTION_FINAL
        if len(after) != 1 or after[0].content != final or messages[-1] != after[0]:
            raise AssertionError(
                "The actual provider input did not produce the expected connection acknowledgment"
            )
    return s["id"]
