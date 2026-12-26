"""Preserve only the decision and result identifiers when the conversation is removed."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.service import digest
from app.authz.audit_actions import TOOL_DISPATCHED, TOOL_HISTORY_RETAINED
from app.models.approval_grant import ApprovalGrant
from app.models.approval_request import ApprovalRequest
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.observability.otlp import trace_id_of
from app.services.audit_service import record_event
from app.tool_gateway.approval_targets import ApprovalTarget


async def record_tool_decision(
    db: AsyncSession, run: ConversationRun, storage_id: str, target: ApprovalTarget
) -> None:
    """An automatic decision has no grant. Keep its actual tier and account at dispatch."""
    await record_event(
        db,
        actor_type="system",
        action=TOOL_DISPATCHED,
        target_type="tool_call",
        target_id=digest([run.id, storage_id]),
        outcome="success",
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        owner_user_id=run.user_id,
        run_id=run.id,
        trace_id=trace_id_of(str(run.id)),
        metadata={
            "agent_id": str(run.agent_id) if run.agent_id else None,
            "resource_key": target.resource_key,
            "connection_ref": target.connection_ref,
            "risk_tier": target.risk_tier,
            "decision": "automatic",
        },
    )


async def retain_tool_history(
    db: AsyncSession, conversation: Conversation, *, actor_id: UUID | None
) -> None:
    """Project grants, including declines, and unmatched receipts without reading results."""
    run, receipt, grant = ConversationRun, ConversationRunToolReceipt, ApprovalGrant
    scope = (
        run.conversation_id == conversation.id,
        run.tenant_id == conversation.tenant_id,
        run.org_id == conversation.org_id,
    )
    receipts = (
        await db.execute(
            select(
                run.id,
                run.agent_id,
                receipt.tool_call_id,
                receipt.resource_key,
                receipt.approval_grant_id,
                receipt.outcome,
                receipt.status,
                receipt.arguments_sha256,
            )
            .join(receipt, receipt.run_id == run.id)
            .where(*scope, receipt.tenant_id == conversation.tenant_id)
        )
    ).all()
    grants = (
        await db.execute(
            select(
                run.id,
                run.agent_id,
                grant.id.label("grant_id"),
                grant.resource_key,
                grant.connection_ref,
                grant.risk_tier,
                grant.status,
                grant.action_index,
                ApprovalRequest.decisions,
                grant.args_digest,
            )
            .select_from(run)
            .join(grant, grant.run_id == run.id)
            .join(ApprovalRequest, ApprovalRequest.id == grant.approval_request_id)
            .where(
                *scope,
                grant.tenant_id == conversation.tenant_id,
                ApprovalRequest.tenant_id == conversation.tenant_id,
                ApprovalRequest.conversation_id == conversation.id,
            )
        )
    ).all()
    if not receipts and not grants:
        return
    decisions = dict(
        (
            await db.execute(
                select(AuditEvent.target_id, AuditEvent.event_metadata).where(
                    AuditEvent.tenant_id == conversation.tenant_id,
                    AuditEvent.org_id == conversation.org_id,
                    AuditEvent.action == TOOL_DISPATCHED,
                    AuditEvent.run_id.in_({str(r.id) for r in receipts if not r.approval_grant_id}),
                )
            )
        )
        .tuples()
        .all()
    )

    async def retain(run_id: UUID, metadata: dict[str, Any]) -> None:
        await record_event(
            db,
            actor_type="user" if actor_id else "system",
            actor_user_id=actor_id,
            action=TOOL_HISTORY_RETAINED,
            target_type="conversation",
            target_id=conversation.id,
            outcome="success",
            tenant_id=conversation.tenant_id,
            org_id=conversation.org_id,
            owner_user_id=conversation.user_id,
            run_id=run_id,
            trace_id=trace_id_of(str(run_id)),
            metadata=metadata,
        )

    by_grant = {r.approval_grant_id: r for r in receipts if r.approval_grant_id}
    for item in grants:
        linked = by_grant.get(item.grant_id)
        verdict = item.status
        if verdict == "consumed" and item.action_index < len(item.decisions or []):
            verdict = "edited" if item.decisions[item.action_index] == "edit" else "approved"
        await retain(
            linked.id if linked else item.id,
            {
                "agent_id": str(item.agent_id) if item.agent_id else None,
                "resource_key": item.resource_key,
                "connection_ref": item.connection_ref,
                "risk_tier": item.risk_tier,
                "decision": verdict,
                "outcome": linked.outcome or linked.status if linked else "not_executed",
                "args_digest": item.args_digest,
            },
        )
    for result in receipts:
        if result.approval_grant_id:
            continue
        facts = decisions.get(digest([result.id, result.tool_call_id])) or {}
        await retain(
            result.id,
            {
                "agent_id": str(result.agent_id) if result.agent_id else None,
                "resource_key": result.resource_key,
                "connection_ref": facts.get("connection_ref"),
                "risk_tier": facts.get("risk_tier"),
                "decision": facts.get("decision", "unrecorded"),
                "outcome": result.outcome or result.status,
                "args_digest": result.arguments_sha256,
            },
        )
