"""A gateway dispatch claims its grant and its journal entry under the run owner lock."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from langgraph.errors import GraphBubbleUp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import emergency
from app.approvals.service import digest
from app.approvals.unattended import blocked_text
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.chat_recovery.fence import current_run_fence, lock_run_fence, open_run_session
from app.chat_recovery.receipts import ToolRecoveryBlocked, current_dispatch
from app.database import SessionTenant, tenant_session
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.tool_gateway.approval_receipt import ApprovalReceipt
from app.tool_gateway.approvals import Authorization, authorize, reask
from app.tool_gateway.availability import prove_archived_dispatch
from app.tool_gateway.contracts import PreparedCall, ToolCallContext, ToolResult
from app.tool_gateway.run_approval import nobody_answers
from app.tools.risk import ToolRiskLevel
from app.tools.tiers import current_approval

logger = logging.getLogger(__name__)


@asynccontextmanager
async def run_session(tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    fence = current_run_fence()
    async with (
        open_run_session(fence)
        if fence
        else tenant_session(SessionTenant(tenant_id), maker=emergency.async_session)
    ) as db:
        yield db


async def _run(
    db: AsyncSession, ctx: ToolCallContext, call: PreparedCall | None = None
) -> ConversationRun | None:
    if not ctx.run_id or not ctx.tenant_id:
        return None
    admitted = call is not None and await prove_archived_dispatch(db, ctx, call)
    fence = current_run_fence()
    if fence:
        run = await lock_run_fence(db, fence)
    else:
        run = await db.scalar(
            select(ConversationRun)
            .where(
                ConversationRun.id == UUID(ctx.run_id),
                ConversationRun.tenant_id == UUID(ctx.tenant_id),
                ConversationRun.status == "running",
                ConversationRun.is_active.is_(True),
            )
            .with_for_update()
        )
    if (
        not run
        or not run.tenant_id
        or not run.org_id
        or str(run.id) != ctx.run_id
        or str(run.tenant_id) != ctx.tenant_id
        or (ctx.org_id and str(run.org_id) != ctx.org_id)
        or (ctx.user_id and str(run.user_id) != ctx.user_id)
        or (ctx.conversation_id and str(run.conversation_id) != ctx.conversation_id)
    ):
        return None
    if not admitted:
        await require_private_actor(db, OrgContext(run.org_id, run.tenant_id, run.user_id))
    return run


@dataclass(frozen=True, slots=True)
class Dispatch:
    refusal: str | None = None
    storage_id: str | None = None
    detached: bool = False
    answer: str | None = None


async def _reserve(
    db: AsyncSession,
    run: ConversationRun,
    call: PreparedCall,
    decision: Authorization,
) -> Dispatch:
    current = current_dispatch(call.call_id)
    storage_id = current.call.storage_id if current else call.call_id
    receipt = await db.get(ConversationRunToolReceipt, (run.id, storage_id))
    if current:
        current.resource_key = decision.target.resource_key
        current.grant_id = decision.grant_id
        if receipt and current.claim:
            return Dispatch(storage_id=storage_id)
        if (
            decision.grant_id
            and run.source == "resume"
            and (run.run_source, run.invoker_type) == ("CHAT", "user")
            and current.call.invocation_id is None
            and not current.call.read_only
            and current.call.tool_name == call.descriptor.call_name
            and current.call.resource_key == decision.target.resource_key
        ):
            ApprovalReceipt(
                decision.grant_id,
                storage_id,
                current.call.tool_name,
                decision.target.resource_key,
                digest(dict(call.arguments)),
                current.call.arguments_sha256,
            ).record(run)
        if receipt:
            if receipt.status != "started" or receipt.owner_generation != run.owner_generation:
                raise ToolRecoveryBlocked("tool_receipt_conflict")
            receipt.resource_key = decision.target.resource_key
            receipt.approval_grant_id = decision.grant_id
    elif receipt:
        if receipt.status == "started" and receipt.effect_kind != "read":
            raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
        return Dispatch(refusal="approval_unavailable")
    else:
        read = call.descriptor.risk.risk_level == ToolRiskLevel.READ_ONLY
        receipt = ConversationRunToolReceipt(
            tenant_id=run.tenant_id,
            org_id=run.org_id,
            run_id=run.id,
            tool_call_id=storage_id,
            tool_name=call.descriptor.call_name,
            arguments_sha256=digest(dict(call.arguments)),
            effect_kind="read" if read else "external_write",
            owner_generation=max(1, run.owner_generation),
            status="started",
            resource_key=decision.target.resource_key,
            approval_grant_id=decision.grant_id,
            outcome=None if read else "unknown",
        )
        db.add(receipt)
    if decision.grant_id is None:
        from app.services.tool_history import record_tool_decision

        await record_tool_decision(db, run, storage_id, decision.target)
    return Dispatch(storage_id=storage_id, detached=current is None)


async def _without_run(db: AsyncSession, ctx: ToolCallContext, call: PreparedCall) -> Dispatch:
    tenant_id = UUID(str(ctx.tenant_id))
    if ctx.org_id and ctx.user_id and (ctx.credential_id or ctx.profile_id or ctx.app_invocation):
        from app.tool_gateway.approval_targets import Subject, current_target

        subject = Subject(tenant_id, UUID(ctx.org_id), UUID(ctx.user_id)).with_account(ctx)
        target, policy = await current_target(
            db,
            subject,
            call.descriptor.resource_key,
            call.arguments,
            profile_id=ctx.profile_id,
            call_id=call.call_id,
        )
        if target.connection_changed(ctx):
            return Dispatch(refusal="connection_required")
    else:
        policy = await current_approval(
            db,
            tenant_id,
            call.descriptor.resource_key,
            arguments=call.arguments,
            call_id=call.call_id,
        )
    if policy is None or policy.blocked:
        return Dispatch(refusal="tool_blocked")
    if policy.requires_approval and not ctx.explicit_invocation:
        return Dispatch(refusal="approval_required")
    return Dispatch()


async def begin_dispatch(
    ctx: ToolCallContext,
    call: PreparedCall,
    session: AsyncSession | None,
    *,
    preview: bool = False,
    max_calls_per_minute: int | None = None,
) -> Dispatch:
    if not ctx.tenant_id:
        return Dispatch(refusal="availability_unknown" if ctx.run_id else None)
    try:
        standalone = not ctx.run_id or ctx.app_invocation
        if standalone and session is not None:
            return await _without_run(session, ctx, call)
        async with run_session(UUID(ctx.tenant_id)) as db:
            if standalone:
                return await _without_run(db, ctx, call)
            run = await _run(db, ctx, call)
            if not run:
                return Dispatch(refusal="availability_unknown")
            decision = await authorize(
                db, ctx, run, call, preview=preview, max_calls_per_minute=max_calls_per_minute
            )
            if decision.refusal:
                return Dispatch(refusal=decision.refusal)
            if preview:
                if decision.target.connection_changed(ctx):
                    return Dispatch(refusal="connection_required")
                return Dispatch(refusal="approval_required" if decision.reask else None)
            if not decision.reask:
                dispatch = await _reserve(db, run, call, decision)
                if not dispatch.refusal:
                    await db.commit()
                return dispatch
            await db.commit()
    except GraphBubbleUp:
        raise
    except Exception:
        logger.warning("tool authorization unavailable at dispatch")
        return Dispatch(refusal="availability_unknown")
    if nobody_answers():
        return Dispatch(refusal=decision.reask, answer=blocked_text(call.descriptor.call_name))
    if ctx.config is not None:
        reask(call, decision)
    return Dispatch(refusal=decision.reask)


async def finish_dispatch(
    ctx: ToolCallContext, dispatch: Dispatch, call: PreparedCall, result: ToolResult
) -> None:
    if not dispatch.storage_id or not ctx.tenant_id:
        return
    current = current_dispatch(call.call_id)
    if current:
        current.outcome = result.outcome
    async with run_session(UUID(ctx.tenant_id)) as db:
        run = await _run(db, ctx, call)
        if not run:
            raise ToolRecoveryBlocked("tool_receipt_conflict")
        receipt = await db.get(ConversationRunToolReceipt, (run.id, dispatch.storage_id))
        if receipt is not None:
            if receipt.status != "started" or receipt.owner_generation != max(
                1, run.owner_generation
            ):
                raise ToolRecoveryBlocked("tool_receipt_conflict")
            receipt.outcome = result.outcome
            if dispatch.detached and result.outcome != "unknown":
                receipt.status = "completed"
            await db.commit()
    if result.outcome == "unknown":
        raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
