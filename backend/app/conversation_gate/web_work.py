"""Resolve an internal parent instruction without accepting child IDs from a web client."""

from html import escape
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.guardrails.pinning import admission_policy_for_run
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.services.independent_job_runs import can_read_independent_child_run, current_job_run


def instruction(text: str) -> str:
    safe = escape(text.strip(), quote=False)
    frame = (
        "The user updated this task through its parent conversation. "
        "This instruction does not approve any action.\n"
        f"<parent-instruction>\n{safe}\n</parent-instruction>"
    )
    if not text.strip() or "\x00" in text or len(frame) > 12000:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return frame


async def parent_policy(
    db: AsyncSession,
    ctx: OrgContext,
    child: Conversation,
    run: ConversationRun,
    *,
    job_id: UUID | None,
    parent_id: UUID | None,
    parent_run_id: UUID | None,
) -> GatePolicy | None:
    if not settings.independent_chat_jobs_enabled or not settings.inbox_agent_sources_enabled:
        raise HTTPException(404, "Conversation not found")
    binding = (
        await db.execute(
            select(IndependentChatJob, ConversationRun)
            .join(ConversationRun, ConversationRun.id == IndependentChatJob.parent_run_id)
            .join(Conversation, Conversation.id == ConversationRun.conversation_id)
            .where(
                IndependentChatJob.id == job_id,
                IndependentChatJob.parent_conversation_id == parent_id,
                IndependentChatJob.parent_run_id == parent_run_id,
                IndependentChatJob.child_conversation_id == child.id,
                IndependentChatJob.child_agent_id == child.agent_id,
                Conversation.id == parent_id,
                Conversation.source.in_(("ui", "draft")),
                ConversationRun.agent_id == IndependentChatJob.parent_agent_id,
                private_scope_predicate(IndependentChatJob, ctx),
                private_scope_predicate(Conversation, ctx),
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not binding or not await can_read_independent_child_run(
        db, context=ctx, conversation_id=child.id, run_id=run.id
    ):
        raise HTTPException(404, "Conversation not found")
    job, parent = binding
    live = await current_job_run(db, job, ctx)
    if not live or live.id != run.id or job.cancel_requested_at or job.timed_out_at:
        raise HTTPException(409, detail={"code": "WEB_CHANGE_CONFLICT"})
    return admission_policy_for_run(parent.metadata_json, ctx.tenant_id)


async def lock_job_authority(
    db: AsyncSession, ctx: OrgContext, child_id: UUID, job_id: UUID | None = None
) -> None:
    from app.authz.independent_job_authority import require_job_authority
    from app.models.conversation_run_steer import ConversationRunSteer

    if job_id is None:
        job_id = await db.scalar(
            select(ConversationRunSteer.sender_task_id)
            .where(
                ConversationRunSteer.conversation_id == child_id,
                ConversationRunSteer.web_change_id.is_not(None),
                ConversationRunSteer.source == "parent_instruction",
                ConversationRunSteer.status == "pending",
                private_scope_predicate(ConversationRunSteer, ctx),
            )
            .limit(1)
        )
        if job_id is None:
            return
    job = await db.scalar(
        select(IndependentChatJob).where(
            IndependentChatJob.id == job_id,
            IndependentChatJob.child_conversation_id == child_id,
            private_scope_predicate(IndependentChatJob, ctx),
        )
    )
    if job is None:
        raise HTTPException(404, "Conversation not found")
    await require_job_authority(db, job, ctx)
