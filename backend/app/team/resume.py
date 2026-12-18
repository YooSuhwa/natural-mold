"""Prove every physical handoff before a chat task follows its original request."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Continuation, ExecutionRequest, Participant
from app.models.tool_connection_wait import ToolConnectionWait


async def follows(
    db: AsyncSession,
    ctx: OrgContext,
    request: ExecutionRequest,
    run: ConversationRun,
    actor: Participant,
    origin: UUID | None,
) -> bool:
    if not origin or request.source_kind != "chat" or request.state != "running":
        return False
    current = run.id
    visited = set()
    while run.id != origin:
        if (
            run.id in visited
            or run.source != "resume"
            or not run.parent_run_id
            or not run.interrupt_id
            or run.execution_contract_version != 1
        ):
            return False
        visited.add(run.id)
        steps = (
            await db.scalars(
                select(Continuation).filter_by(
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    request_id=request.request_id,
                    input_revision=request.revision,
                    target_run_id=run.parent_run_id,
                    resumed_run_id=run.id,
                )
            )
        ).all()
        if len(steps) != 1 or not steps[0].consumed_at:
            return False
        step = steps[0]
        if run.id == current and step.decision_ref != run.interrupt_id:
            return False
        if step.wait_kind == "connection":
            try:
                wait_id = UUID(step.wait_ref)
            except ValueError:
                return False
            wait = await db.scalar(
                select(ToolConnectionWait.id).filter_by(
                    id=wait_id,
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    user_id=ctx.user_id,
                    conversation_id=run.conversation_id,
                    source_run_id=run.parent_run_id,
                    continuation_run_id=run.id,
                    target_kind="checkpoint",
                    status="released",
                    continuation="resumed",
                )
            )
            if not wait or step.wait_ref != str(wait):
                return False
        elif step.wait_kind != "approval" or step.wait_ref != str(run.parent_run_id):
            return False
        previous = await db.scalar(
            select(ConversationRun)
            .join(Participant, Participant.run_id == ConversationRun.id)
            .where(
                private_run_predicate(ctx),
                ConversationRun.status == "interrupted",
                ConversationRun.id == run.parent_run_id,
                ConversationRun.conversation_id == request.conversation_id,
                ConversationRun.agent_id == run.agent_id,
                ConversationRun.interrupt_id == step.decision_ref,
                ConversationRun.execution_contract_version == 1,
                ConversationRun.cancel_requested_at.is_(None),
                Participant.request_id == request.request_id,
                Participant.path_id == actor.path_id,
                Participant.caller_user_id == actor.caller_user_id,
                Participant.billing_scope == actor.billing_scope,
                Participant.actor_agent_id == actor.actor_agent_id,
                Participant.parent_path_id == actor.parent_path_id,
                Participant.credential_subject_user_id == actor.credential_subject_user_id,
                Participant.on_behalf_of_user_id == actor.on_behalf_of_user_id,
                Participant.resource_owner_user_id == actor.resource_owner_user_id,
                Participant.policy_version == actor.policy_version,
            )
            .execution_options(populate_existing=True)
        )
        if not previous or any(
            (previous.metadata_json or {}).get(key) != (run.metadata_json or {}).get(key)
            for key in ("basic_tools_v2", "search_version", "skill_policy_mode")
        ):
            return False
        run = previous
    return True
