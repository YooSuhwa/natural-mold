from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from langchain_core.tools import BaseTool
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.execution_mode import available
from app.chat_recovery.identity import child_runtime_pin, recovery_runtime_digest
from app.config import settings
from app.team.settings import read_policy
from app.team.tools import TeamTool, tools

_offered: ContextVar[AgentConfig | None] = ContextVar("team_offer", default=None)


async def eligible(db: AsyncSession, parent: AgentConfig, child: AgentConfig) -> bool:
    ctx = parent.org_context
    if (
        not settings.team_messaging_enabled
        or not settings.team_messaging_budget
        or not settings.inbox_agent_sources_enabled
        or not available(ctx.tenant_id, ctx.org_id)
        or not parent.agent_id
        or not child.agent_id
        or parent.org_context != child.org_context
        or parent.run_path != "chat"
        or parent.room_execution
        or parent.runtime_profile != "standard"
        or parent.goal_context
        or parent.async_subagents
        or parent.conversation_messages
        or parent.user_id != str(ctx.user_id)
        or child.user_id != str(ctx.user_id)
        or not child_runtime_pin(child, {"tools": []})
    ):
        return False
    root = (await read_policy(db, ctx, UUID(parent.agent_id))).effective
    target = (await read_policy(db, ctx, UUID(child.agent_id))).effective
    return (root.team_parent and target.team_parent) or (root.team_peer and target.team_peer)


@contextmanager
def offer_child(cfg: AgentConfig | None) -> Iterator[None]:
    token = _offered.set(cfg)
    try:
        yield
    finally:
        _offered.reset(token)


async def background_replies(cfg: AgentConfig) -> bool:
    from app.database import tenant_session

    ctx = cfg.org_context
    if (
        not cfg.async_subagents
        or not settings.team_messaging_enabled
        or not settings.team_messaging_budget
        or not settings.inbox_agent_sources_enabled
        or not cfg.agent_id
        or not available(ctx.tenant_id, ctx.org_id)
        or cfg.run_path != "chat"
        or cfg.runtime_profile != "standard"
        or cfg.goal_context
        or cfg.goal_followup
        or cfg.room_execution
        or cfg.independent_job
        or cfg.user_id != str(ctx.user_id)
        or not recovery_runtime_digest(cfg, version=2)
    ):
        return False
    async with tenant_session(ctx) as db:
        if not (await read_policy(db, ctx, UUID(cfg.agent_id))).effective.team_parent:
            return False
        for target in cfg.async_subagents:
            if (await read_policy(db, ctx, UUID(target.agent_id))).effective.team_parent:
                return True
    return False


def offer_tools(cfg: AgentConfig, existing: list[BaseTool], *, background: bool = False) -> bool:
    """Whether the agent needs ``TeamModelMiddleware``: with the tools, which are added here, or
    only to keep what it read in an earlier run of its chat."""
    child = _offered.get() is cfg
    earlier = cfg.run_path == "chat" and bool(cfg.subagents_config or cfg.async_subagents)
    if not child:
        specs = cfg.subagents_config or ()
        if not background and not any(
            type(t) is TeamTool for spec in specs for t in spec.get("tools", ())
        ):
            return earlier
        if cfg.run_path != "chat" or not recovery_runtime_digest(cfg, version=2):
            return earlier
    options = tools(child=child)
    if {t.name for t in options} & {t.name for t in existing}:
        return earlier
    existing.extend(options)
    return True


def withdraw_tools(cfg: AgentConfig) -> None:
    """A chat works toward a goal without team tools. Its subagents are prepared before the run
    learns of the goal, and the agent is only offered the tools if one of them has them."""
    for spec in cfg.subagents_config or ():
        spec["tools"] = [tool for tool in spec["tools"] if type(tool) is not TeamTool]


async def prepared_agents(
    db: AsyncSession, cfg: AgentConfig, children: list[UUID]
) -> dict[UUID, int]:
    ctx = cfg.org_context
    if (
        not settings.team_messaging_enabled
        or not settings.team_messaging_budget
        or not settings.inbox_agent_sources_enabled
        or not available(ctx.tenant_id, ctx.org_id)
        or not cfg.agent_id
        or cfg.run_path != "chat"
        or cfg.room_execution
        or cfg.runtime_profile != "standard"
        or cfg.goal_context
        or cfg.goal_followup
        or cfg.independent_job
        or cfg.user_id != str(ctx.user_id)
    ):
        return {}
    parent = UUID(cfg.agent_id)
    root = await read_policy(db, ctx, parent)
    if not (root.effective.team_parent or root.effective.team_peer):
        return {}
    revisions = {}
    for agent in children:
        child = await read_policy(db, ctx, agent)
        if (root.effective.team_parent and child.effective.team_parent) or (
            root.effective.team_peer and child.effective.team_peer
        ):
            revisions[agent] = child.revision
    if revisions:
        revisions[parent] = root.revision
    return revisions


def may_split(cfg: AgentConfig) -> bool:
    """Whether the agent is one whose chat can share its work out to linked agents."""
    return bool(
        settings.team_split_enabled
        and settings.team_messaging_enabled
        and cfg.subagents_config
        and not cfg.tools_config
        and not cfg.agent_skills
        and not cfg.model_fallback_chain
        and not cfg.async_subagents
        and not cfg.workflow_tools
        and not cfg.conversation_messages
    )


async def split_candidate(run_id: UUID, cfg: AgentConfig) -> bool:
    from sqlalchemy import select

    from app.database import tenant_session
    from app.feature_settings import child_instructions_allowed
    from app.models.conversation_run import ConversationRun
    from app.services import agent_execution_runtime

    if not may_split(cfg):
        return False
    ctx = cfg.org_context
    children = [m.agent_id for m in cfg.child_spend_models.values() if m.agent_id]
    async with tenant_session(ctx, maker=agent_execution_runtime.async_session) as db:
        version = await db.scalar(
            select(ConversationRun.execution_contract_version).filter_by(
                id=run_id,
                source="chat",
                run_source="CHAT",
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                user_id=ctx.user_id,
            )
        )
        return (
            version == 1
            and await child_instructions_allowed(db, ctx)
            and bool(await prepared_agents(db, cfg, children))
        )
