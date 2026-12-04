"""Current actor and link metadata for authorizing a prepared room graph."""

from uuid import UUID

from sqlalchemy import and_, case, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Load, joinedload, load_only, raiseload, selectinload, with_expression

from app.authz.broken_links import INCLUDE_BROKEN
from app.authz.org_context import OrgContext
from app.authz.runtime_access_planner import runtime_access_enforced
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.model import Model
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool

_ACTOR_METADATA = "room_actor_metadata"


def _capability_options(*, clock_approval: bool = False) -> tuple[Load, ...]:
    # The legacy planner follows each carrier's credential to compare its ownership.
    credential = load_only(
        Credential.id,
        Credential.user_id,
        Credential.is_system,
        Credential.org_id,
        Credential.tenant_id,
        raiseload=True,
    )
    tool = joinedload(AgentToolLink.tool).options(
        load_only(
            Tool.id,
            Tool.name,
            Tool.definition_key,
            Tool.enabled,
            Tool.is_system,
            Tool.user_id,
            Tool.org_id,
            Tool.tenant_id,
            Tool.registration_state,
            Tool.credential_mode,
            Tool.credential_definition_key,
            Tool.credential_id,
            raiseload=True,
        ),
        joinedload(Tool.credential).options(credential),
    )
    if clock_approval:
        tool = tool.options(
            with_expression(
                Tool.parameters,
                case((Tool.definition_key == "builtin:current_datetime", Tool.parameters)),
            )
        )
    server = joinedload(McpTool.server).options(
        load_only(
            McpServer.id,
            McpServer.name,
            McpServer.status,
            McpServer.is_system,
            McpServer.user_id,
            McpServer.org_id,
            McpServer.tenant_id,
            McpServer.registration_state,
            McpServer.registration_fingerprint,
            McpServer.credential_mode,
            McpServer.credential_definition_key,
            McpServer.credential_id,
            raiseload=True,
        ),
        joinedload(McpServer.credential).options(credential),
    )
    mcp_tool = joinedload(AgentMcpToolLink.mcp_tool).options(
        load_only(
            McpTool.id,
            McpTool.name,
            McpTool.enabled,
            McpTool.review_state,
            McpTool.approved_fingerprint,
            McpTool.server_id,
            raiseload=True,
        ),
        server,
    )
    actor = Load(Agent)
    return (
        actor.joinedload(Agent.llm_credential).options(credential),
        actor.selectinload(Agent.tool_links).options(
            load_only(AgentToolLink.required, AgentToolLink.link_status, raiseload=True),
            tool,
        ),
        actor.selectinload(Agent.mcp_tool_links).options(
            load_only(AgentMcpToolLink.required, AgentMcpToolLink.link_status, raiseload=True),
            mcp_tool,
        ),
        actor.selectinload(Agent.skill_links).options(
            load_only(AgentSkillLink.required, AgentSkillLink.link_status, raiseload=True),
            joinedload(AgentSkillLink.skill).load_only(
                Skill.id,
                Skill.name,
                Skill.user_id,
                Skill.is_system,
                Skill.org_id,
                Skill.tenant_id,
                raiseload=True,
            ),
        ),
    )


async def load_room_actor_metadata(
    db: AsyncSession,
    context: OrgContext,
    actor_id: UUID,
    *,
    root: bool,
    clock_approval: bool = False,
) -> Agent | None:
    eligible = and_(
        Agent.org_id == context.org_id,
        Agent.tenant_id == context.tenant_id,
        Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
        Agent.archived_at.is_(None),
    )
    identity_columns = (
        Agent.id,
        Agent.name,
        Agent.user_id,
        Agent.org_id,
        Agent.tenant_id,
        Agent.runtime_name,
        Agent.runtime_profile,
        Agent.archived_at,
        Agent.identity_mode,
    )
    clock_fields = (Agent.middleware_configs,) if root and clock_approval else ()
    stmt = (
        select(Agent)
        .where(Agent.id == actor_id, eligible)
        .options(
            raiseload("*"),
            load_only(
                *identity_columns,
                Agent.model_id,
                Agent.llm_credential_id,
                Agent.model_fallback_list,
                *clock_fields,
                raiseload=True,
            ),
            joinedload(Agent.model).load_only(Model.id, raiseload=True),
            *_capability_options(clock_approval=bool(clock_fields)),
        )
    )
    if root:
        # Only the legacy planner traverses a child's resources when authorizing the root.
        child = joinedload(AgentSubAgentLink.sub_agent.and_(eligible)).load_only(
            *identity_columns, raiseload=True
        )
        if not runtime_access_enforced():
            child = child.options(*_capability_options())
        stmt = stmt.options(
            selectinload(Agent.sub_agent_links).options(
                load_only(
                    AgentSubAgentLink.required, AgentSubAgentLink.link_status, raiseload=True
                ),
                child,
            )
        )
    # A worker may already hold a fully hydrated graph in this session. Keep the
    # authority refresh (including its child/link loads) in its own identity map keys.
    actor = await db.scalar(
        stmt.execution_options(
            identity_token=f"{_ACTOR_METADATA}:clock" if clock_fields else _ACTOR_METADATA,
            populate_existing=True,
            autoflush=False,
            **{INCLUDE_BROKEN: True},
        )
    )
    if (
        root
        and actor is not None
        and any(
            link.sub_agent is None and link.link_status == "active"
            for link in actor.sub_agent_links
        )
    ):
        return None
    return actor
