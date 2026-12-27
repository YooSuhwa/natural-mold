"""Check the live policy and consume the matching approval immediately before dispatch."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from langgraph.types import interrupt
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.guarded_arguments import argument_proof, reapproval_args
from app.approvals.service import digest
from app.config import settings
from app.models.approval_grant import ApprovalGrant
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.tool_gateway.approval_targets import ApprovalTarget, Subject, current_target
from app.tool_gateway.contracts import PreparedCall, ToolCallContext
from app.tool_gateway.limits import reserve_window


@dataclass(frozen=True, slots=True)
class Authorization:
    target: ApprovalTarget
    grant_id: UUID | None = None
    refusal: str | None = None
    reask: str | None = None


async def consume(
    db: AsyncSession,
    *,
    scope: Subject,
    grant_id: UUID,
    asked_run_id: UUID,
    run_id: UUID,
    call_id: str,
    args_digest: str,
    target: ApprovalTarget,
) -> UUID | None:
    """A decided grant remains usable after its decision deadline. Only one UPDATE wins."""
    grant = ApprovalGrant
    card = ApprovalRequest
    authorized = (
        select(card.id)
        .where(
            card.id == grant.approval_request_id,
            card.tenant_id == scope.tenant_id,
            card.org_id == scope.org_id,
            card.subject_user_id == scope.user_id,
            card.run_id == asked_run_id,
            card.resumed_run_id == run_id,
            card.decided_by == card.decider_user_id,
            card.status.in_(("approved", "edited")),
        )
        .exists()
    )
    return await db.scalar(
        update(grant)
        .where(
            grant.id == grant_id,
            grant.tenant_id == scope.tenant_id,
            grant.org_id == scope.org_id,
            grant.subject_user_id == scope.user_id,
            grant.run_id == asked_run_id,
            grant.tool_call_id == call_id,
            grant.resource_key == target.resource_key,
            grant.args_digest == args_digest,
            grant.status.in_(("approved", "edited")),
            grant.definition_fingerprint.is_not_distinct_from(target.definition_fingerprint),
            grant.destination_fingerprint.is_not_distinct_from(target.destination_fingerprint),
            grant.connection_ref.is_not_distinct_from(target.connection_ref),
            grant.connection_revision.is_not_distinct_from(target.connection_revision),
            authorized,
        )
        .values(
            status="consumed",
            consumed_run_id=run_id,
            consumed_at=func.now(),
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
        .returning(grant.id)
    )


def _changed(grant: ApprovalGrant, target: ApprovalTarget, args_digest: str) -> str | None:
    if grant.args_digest != args_digest:
        return "arguments_changed"
    if grant.connection_ref != target.connection_ref or (
        grant.connection_revision != target.connection_revision
    ):
        return "account_changed"
    if grant.destination_fingerprint != target.destination_fingerprint:
        return "destination_changed"
    if grant.resource_key != target.resource_key or (
        grant.definition_fingerprint != target.definition_fingerprint
    ):
        return "definition_changed"
    if grant.risk_tier < target.risk_tier:
        return "tier_changed"
    return None


async def grant_for_call(
    db: AsyncSession, run: ConversationRun, call_id: str
) -> ApprovalGrant | None:
    query = (
        select(ApprovalGrant)
        .join(ApprovalRequest, ApprovalRequest.id == ApprovalGrant.approval_request_id)
        .where(
            ApprovalGrant.tenant_id == run.tenant_id,
            ApprovalGrant.org_id == run.org_id,
            ApprovalGrant.subject_user_id == run.user_id,
            ApprovalRequest.conversation_id == run.conversation_id,
            ApprovalRequest.run_id == ApprovalGrant.run_id,
            ApprovalRequest.resumed_run_id == run.id,
            ApprovalGrant.tool_call_id == call_id,
        )
    )
    return (await db.scalars(query)).one_or_none()


async def authorize(
    db: AsyncSession,
    ctx: ToolCallContext,
    run: ConversationRun,
    call: PreparedCall,
    *,
    preview: bool = False,
    max_calls_per_minute: int | None = None,
) -> Authorization:
    if run.tenant_id is None:
        raise ValueError("missing_approval_tenant")
    scope = Subject(run.tenant_id, run.org_id, run.user_id).with_account(ctx)
    tool = call.descriptor
    target, policy = await current_target(
        db,
        scope,
        tool.resource_key,
        call.arguments,
        profile_id=ctx.profile_id,
        definition=tool.definition_fingerprint or None,
        destination=tool.destination_fingerprint or None,
        call_id=call.call_id,
    )
    if policy is None or policy.blocked:
        return Authorization(target, refusal="tool_blocked")
    if run.run_source == "TRIGGER" and target.risk_tier == 3 and not policy.preapproved:
        return Authorization(target, refusal="scheduled_approval_required")
    grant = await grant_for_call(db, run, call.call_id)
    if grant is None:
        if policy.unscheduled:
            return Authorization(target, refusal="scheduled_approval_required")
        if target.connection_changed(ctx):
            return Authorization(target, reask="account_changed")
        if policy.requires_approval and settings.approval_grants_enforced:
            return Authorization(target, reask="approval_required")
    elif grant.status not in {"approved", "edited"}:
        return Authorization(target, refusal="approval_unavailable")
    hashed = digest(dict(call.arguments))
    reason = None
    if grant is not None:
        reason = (
            "account_changed" if target.connection_changed(ctx) else _changed(grant, target, hashed)
        )
    if preview:
        return Authorization(target, reask=reason if settings.approval_grants_enforced else None)
    if reason and grant is not None:
        await db.execute(
            update(ApprovalGrant)
            .where(
                ApprovalGrant.id == grant.id,
                ApprovalGrant.status.in_(("approved", "edited")),
            )
            .values(status="invalidated", invalid_reason=reason)
        )
        if settings.approval_grants_enforced:
            return Authorization(target, reask=reason)
        grant = None
    if max_calls_per_minute is not None and not await reserve_window(
        db, run.tenant_id, run.user_id, tool.resource_key, max_calls_per_minute
    ):
        return Authorization(target, refusal="tool_rate_limited")
    if grant is None:
        return Authorization(target)
    used = await consume(
        db,
        scope=scope,
        grant_id=grant.id,
        asked_run_id=grant.run_id,
        run_id=run.id,
        call_id=call.call_id,
        args_digest=hashed,
        target=target,
    )
    if not used and settings.approval_grants_enforced:
        return Authorization(target, refusal="approval_unavailable")
    return Authorization(target, used)


def reask(call: PreparedCall, decision: Authorization) -> None:
    """Pause at the tool node if a different destination, account or payload now needs review."""
    shown = reapproval_args(call.call_id, call.arguments)
    action = {
        "name": call.descriptor.call_name,
        "tool_call_id": call.call_id,
        "args": shown,
        "approval_reason": decision.reask,
        **decision.target.display(),
    }
    review = {
        "action_name": call.descriptor.call_name,
        "allowed_decisions": ["approve", "reject"],
        "approval_target": decision.target.identity(),
    }
    if shown != call.arguments:
        review["guarded_arguments"] = argument_proof(call.call_id, shown, dict(call.arguments))
    interrupt({"action_requests": [action], "review_configs": [review]})
