"""Validate managed model choices without changing a running conversation or approval."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyContext, MoldyProfile
from app.schemas.moldy import PreviousExecution
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.moldy_context import resolve_main_target, stale_context


def selection(agent: Agent) -> str:
    return ag_ui_request_digest([str(agent.id), str(agent.model_id), agent.updated_at.isoformat()])


async def check_running_model(
    db: AsyncSession, ctx: OrgContext, cid: UUID, expected: str | None
) -> None:
    from app.feature_settings import MOLDY_MAIN, effective_setting

    profile_id = await db.scalar(
        select(MoldyContext.profile_id).where(
            private_scope_predicate(MoldyContext, ctx),
            MoldyContext.execution_conversation_id == cid,
            MoldyContext.active.is_(True),
            MoldyContext.purpose == "main",
        )
    )
    if not profile_id or (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        raise conversation_not_found()
    await check_model(db, ctx, profile_id, expected=expected)


async def check_model(
    db: AsyncSession, ctx: OrgContext, profile_id: UUID, *, expected: str | None = None
) -> None:
    from app.services.moldy_sessions import _agent_model, _models, profile_for

    profile = await profile_for(db, ctx)
    if not profile or profile.id != profile_id:
        raise conversation_not_found()
    current = await _agent_model(db, ctx, profile)
    fallback = await db.scalar(
        select(Agent.model_fallback_list).where(
            private_scope_predicate(Agent, ctx), Agent.id == profile.agent_id
        )
    )
    if (
        fallback
        or (expected is not None and str(current) != expected)
        or not any(choice.id == current for choice in await _models(db, ctx, current_authz()))
    ):
        raise ConflictError(
            "MOLDY_MODEL_REQUIRED",
            "선택한 모델을 사용할 수 없어요. 사용할 모델을 다시 선택해 주세요.",
        )


async def choose(
    db: AsyncSession,
    ctx: OrgContext,
    profile: MoldyProfile,
    previous: PreviousExecution,
    model_id: UUID,
    expected: str,
) -> None:
    await resolve_main_target(db, ctx, previous.conversation_id, previous.main, lock=True)
    agent = await db.scalar(
        select(Agent)
        .where(
            private_scope_predicate(Agent, ctx),
            Agent.id == profile.agent_id,
            Agent.is_moldy_managed.is_(True),
        )
        .execution_options(populate_existing=True)
    )
    if (
        not agent
        or selection(agent) != expected
        or agent.model_params
        or agent.model_fallback_list
        or agent.llm_credential_id
    ):
        raise stale_context()
    if agent.model_id == model_id:
        return
    if await busy_for_change(db, ctx, agent.id):
        raise ConflictError(
            "MOLDY_MODEL_BUSY", "대기 중인 작업이나 승인이 끝나면 모델을 변경해 주세요."
        )
    from app.services.moldy_access import revoke_all

    await revoke_all(db, ctx, profile)
    agent.model_id = model_id
    await db.flush()


async def busy_for_change(db: AsyncSession, ctx: OrgContext, agent_id: UUID) -> bool:
    busy = await db.scalar(
        select(ConversationRun.id)
        .where(
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.agent_id == agent_id,
            ConversationRun.is_active.is_(True)
            | ConversationRun.status.in_(("running", "queued", "canceling")),
        )
        .limit(1)
    )
    approval = await db.scalar(
        select(ApprovalRequest.id)
        .join(Conversation, Conversation.id == ApprovalRequest.conversation_id)
        .where(
            private_scope_predicate(Conversation, ctx),
            Conversation.agent_id == agent_id,
            ApprovalRequest.status == "pending",
        )
        .limit(1)
    )
    return bool(
        busy
        or approval
        or await db.scalar(
            select(ConversationRunInput.id)
            .join(Conversation, Conversation.id == ConversationRunInput.conversation_id)
            .where(
                private_scope_predicate(Conversation, ctx),
                ConversationRunInput.agent_id == agent_id,
                ConversationRunInput.status == "pending",
            )
            .limit(1)
        )
    )
