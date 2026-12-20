from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import require_agent_run
from app.authz.moldy_documents import approved_links
from app.authz.moldy_links import approved_step
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.moldy import MoldyContext, MoldyProfile
from app.models.skill import AgentSkillLink


async def reference_target(db: AsyncSession, ctx: OrgContext, conversation_id: UUID | None):
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        return None
    query = (
        select(Agent.id, Conversation.id)
        .select_from(MoldyContext)
        .join(MoldyProfile, MoldyProfile.id == MoldyContext.profile_id)
        .join(Agent, Agent.id == MoldyProfile.agent_id)
        .join(Conversation, Conversation.id == MoldyContext.execution_conversation_id)
        .where(
            private_scope_predicate(MoldyContext, ctx),
            private_scope_predicate(MoldyProfile, ctx),
            private_scope_predicate(Agent, ctx),
            private_scope_predicate(Conversation, ctx),
            MoldyContext.active.is_(True),
            MoldyContext.purpose == "main",
            MoldyContext.main_generation == MoldyProfile.main_generation,
            MoldyContext.main_conversation_id == MoldyProfile.main_conversation_id,
            MoldyProfile.provision_state == "ready",
            Conversation.agent_id == Agent.id,
            Conversation.source.in_(("ui", "draft")),
            Agent.is_moldy_managed.is_(True),
            Agent.identity_mode == "fixed",
            Agent.status == "active",
            Agent.archived_at.is_(None),
            Agent.runtime_profile == "standard",
        )
    )
    if conversation_id is not None:
        query = query.where(Conversation.id == conversation_id)
    return (await db.execute(query)).one_or_none()


async def reference_pin(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, conversation_id: UUID, skill_id: UUID
) -> str | None:
    target = await reference_target(db, ctx, conversation_id)
    if target is None:
        from app.authz.moldy_tasks import continued_execution

        successor = await continued_execution(db, ctx, conversation_id)
        if successor is not None:
            target = await reference_target(db, ctx, successor)
    if target is None or target[0] != agent_id:
        return None
    await require_agent_run(ctx, agent_id)
    link = await db.get(AgentSkillLink, (agent_id, skill_id), populate_existing=True)
    if not link:
        return None
    if link.config:
        if await approved_links(db, ctx, [link]):
            return str(link.config["moldy_default"]["version_id"])
        return None
    step = await approved_step(db, ctx, link, "skill")
    return str(step.id) if step else None
