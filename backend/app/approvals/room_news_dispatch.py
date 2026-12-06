"""Bind one approved news lookup to its requester's exact physical resume."""

from __future__ import annotations

import hmac
import re
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import Text, cast, func, literal, select, update
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.agent_runtime.room_news_access import require_room_news_selection
from app.agent_runtime.room_news_connection import run_news_selection
from app.approvals import service
from app.approvals.room_display import room_action_metadata
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_execution_preflight_current
from app.authz.room_execution_wait import check_resumed_room_intent, room_approval_decision_audited
from app.chat_recovery.fence import current_run_fence, lock_run_fence
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL, room_news_query
from app.conversation_runs.room_controls import supports_room_controls
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.services.ag_ui_request_digest import SHA256_VERSION, ag_ui_request_digest, receipt_digests

_APPROVAL = "room_news_approval_digest"
_DISPATCH = "room_news_dispatch_digest"


def _invalid() -> GateRejected:
    return GateRejected(GateReason.INVALID_ADMISSION)


async def _write_once(db: AsyncSession, run_id: UUID, field: str, value: str) -> bool:
    """Update only the reserved member, preserving concurrent run and interrupt metadata."""
    metadata = ConversationRun.metadata_json
    if db.get_bind().dialect.name == "postgresql":
        absent = metadata[field].is_(None)
        updated = func.jsonb_set(
            cast(metadata, JSONB),
            literal([field], type_=ARRAY(Text)),
            func.to_jsonb(literal(value, type_=Text)),
        )
    else:
        absent = func.json_type(metadata, f"$.{field}").is_(None)
        updated = func.json_set(metadata, f"$.{field}", value)
    return (
        await db.scalar(
            update(ConversationRun)
            .where(ConversationRun.id == run_id, absent)
            .values(metadata_json=updated)
            .returning(ConversationRun.id)
            .execution_options(synchronize_session=False)
        )
        is not None
    )


async def check_news_approval_pin(
    db: AsyncSession,
    context: RoomExecutionContext,
    run: ConversationRun,
    slot_id: str,
    call: Mapping[str, Any],
    *,
    issue: bool,
) -> None:
    """Seal the checked native cell on first recording, then verify it at every use."""
    selection = run_news_selection(run)
    if (
        not room_execution_preflight_current(db, context)
        or not supports_room_controls(context.control_version)
        or context.identity_mode != "per_user"
        or context.credential_subject_user_id != context.user_id
        or selection is None
        or run.status != "interrupted"
        or run.cancel_requested_at is not None
        or run.interrupt_id != slot_id
        or not re.fullmatch(r"[0-9a-f]{32}", slot_id)
        or (run.user_id, run.conversation_id, run.agent_id, run.org_id, run.tenant_id)
        != (
            context.user_id,
            context.conversation_id,
            context.agent_id,
            context.org_id,
            context.tenant_id,
        )
        or (issue and (context.run_id != run.id or context.access != "execute"))
        or set(call) != {"name", "args", "id", "type"}
        or call.get("type") != "tool_call"
        or call.get("name") != ROOM_NEWS_TOOL
        or not isinstance(call_id := call.get("id"), str)
        or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}", call_id)
    ):
        raise _invalid()
    canonical = ag_ui_request_digest(
        [
            "room.news.approval.v1",
            str(context.org_id),
            str(context.room_id),
            str(context.request_id),
            str(context.task_id),
            str(context.assignment_id),
            str(context.binding_id),
            str(context.member_period_id),
            str(context.user_id),
            str(context.agent_id),
            str(context.room_agent_id),
            str(context.conversation_id),
            str(run.id),
            context.policy_version,
            context.policy_hash,
            str(selection.tool_id),
            str(selection.credential_id),
            slot_id,
            call_id,
            room_news_query(call["args"]),
        ]
    )
    digests = receipt_digests(context.tenant_id, canonical, prohibit_original=True)
    if issue:
        _, digest = digests.select(None)
        if await _write_once(db, run.id, _APPROVAL, digest):
            await db.refresh(run, attribute_names=["metadata_json"])
            return
    stored = await db.scalar(
        select(ConversationRun.metadata_json[_APPROVAL].as_string()).where(
            ConversationRun.id == run.id
        )
    )
    if (
        not isinstance(stored, str)
        or not re.fullmatch(r"[0-9a-f]{64}", stored)
        or not any(
            version != SHA256_VERSION and hmac.compare_digest(candidate, stored)
            for version, candidate in digests.values.items()
        )
    ):
        raise _invalid()


async def require_room_news_dispatch_approval(
    db: AsyncSession, context: RoomExecutionContext, query: str, call_id: str
) -> None:
    """Consume the approved physical call once. The caller commits before sending the GET."""
    fence = current_run_fence()
    if (
        fence is None
        or context.access != "execute"
        or context.approval_id is not None
        or context.question_id is not None
        or (fence.run_id, fence.conversation_id) != (context.run_id, context.conversation_id)
    ):
        raise _invalid()
    await acquire_execution_proof(db, context)
    child = await lock_run_fence(db, fence)
    selection = run_news_selection(child)
    if (
        child.source != "resume"
        or child.parent_run_id is None
        or child.cancel_requested_at is not None
        or selection is None
    ):
        raise _invalid()
    result = await db.execute(
        select(ConversationRun, RoomAssignment, ApprovalRequest)
        .select_from(ApprovalRequest)
        .join(ConversationRun, ConversationRun.id == ApprovalRequest.run_id)
        .join(RoomAssignment, RoomAssignment.id == ApprovalRequest.room_assignment_id)
        .where(
            ConversationRun.id == child.parent_run_id,
            RoomAssignment.id == context.assignment_id,
            RoomAssignment.binding_id == context.binding_id,
            ApprovalRequest.resumed_run_id == child.id,
            ApprovalRequest.interrupt_id == ConversationRun.interrupt_id,
            ApprovalRequest.status == "approved",
            ApprovalRequest.channel == "inbox",
            ApprovalRequest.room_resume_encrypted.is_(None),
        )
        .options(lazyload("*"))
        .execution_options(populate_existing=True)
    )
    row = result.tuples().one_or_none()
    if row is None:
        raise _invalid()
    parent, assignment, approval = row
    call = {"type": "tool_call", "name": ROOM_NEWS_TOOL, "args": {"query": query}, "id": call_id}
    if (
        run_news_selection(parent) != selection
        or approval.decisions != ["approve"]
        or approval.namespace != []
        or approval.actions != [room_action_metadata(("approve", "reject"))]
        or (approval.policy_version, approval.policy_hash)
        != (context.policy_version, context.policy_hash)
        or approval.args_digest != service.args_digest({"action_requests": [call]})
        or not await room_approval_decision_audited(db, context, resumed=approval)
    ):
        raise _invalid()
    await check_resumed_room_intent(db, child, parent, assignment)
    await check_news_approval_pin(db, context, parent, approval.interrupt_id, call, issue=False)
    await require_room_news_selection(db, context, selection, active=True)
    approved_digest = (parent.metadata_json or {}).get(_APPROVAL)
    if not isinstance(approved_digest, str) or not await _write_once(
        db, child.id, _DISPATCH, approved_digest
    ):
        raise _invalid()
