"""An interactive link pins the reviewed definition independently of per-call approval."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.registration_state import registered
from app.authz.scoping import private_scope_predicate
from app.authz.tool_blocks import blocked_tool_ids
from app.authz.tool_definitions import DefinitionPin
from app.chat_recovery.identity import recovery_digest
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.mcp import review
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.moldy import MoldyConfirmation, MoldyStep, MoldyWork
from app.models.skill import Skill


def links(ctx: OrgContext, agent: UUID, kind: str, resource: UUID):
    return (
        select(MoldyStep)
        .join(MoldyWork, MoldyWork.id == MoldyStep.work_id)
        .join(MoldyConfirmation, MoldyConfirmation.step_id == MoldyStep.id)
        .where(
            private_scope_predicate(MoldyWork, ctx),
            private_scope_predicate(MoldyStep, ctx),
            private_scope_predicate(MoldyConfirmation, ctx),
            MoldyWork.operation == "link." + kind,
            MoldyStep.source_ref == agent,
            MoldyStep.args_ref == resource,
            MoldyConfirmation.target_id == resource,
            MoldyConfirmation.decision == "connect",
            MoldyStep.state == "connected",
            MoldyStep.step_key == "connect",
        )
    )


async def version(db: AsyncSession, ctx: OrgContext, kind: str, key: UUID) -> str:
    if kind == "mcp_tool":
        row = (
            await db.execute(
                select(McpTool, McpServer)
                .join(McpServer, McpServer.id == McpTool.server_id)
                .where(McpTool.id == key, private_scope_predicate(McpServer, ctx))
                .execution_options(
                    populate_existing=True, identity_token=(ctx.tenant_id, ctx.org_id, key)
                )
            )
        ).one_or_none()
        if row:
            tool, server = row
            if (
                registered(server)
                and review.is_usable(tool)
                and not await blocked_tool_ids(db, ctx.org_id, ctx.user_id, [key])
            ):
                pin = DefinitionPin.mcp(ctx.tenant_id, tool, server, False)
                return recovery_digest(
                    ctx.tenant_id,
                    "main-link",
                    [
                        pin.version,
                        tool.name,
                        tool.input_schema,
                        tool.description,
                        tool.annotations_json,
                    ],
                )
    elif kind == "skill":
        from app.authz.moldy_documents import HASHES, allowed
        from app.skills.intake.evidence import verify

        skill = await db.scalar(
            select(Skill)
            .where(private_scope_predicate(Skill, ctx), Skill.id == key)
            .execution_options(
                populate_existing=True, identity_token=(ctx.tenant_id, ctx.org_id, key)
            )
        )
        if (
            skill
            and skill.slug not in HASHES
            and not skill.credential_requirements
            and not skill.is_dirty
            and await allowed(db, ctx, key, skill.slug)
        ):
            evidence = await verify(db, ctx, skill, required=True)
            if evidence:
                return recovery_digest(
                    ctx.tenant_id,
                    "main-link",
                    [
                        str(skill.id),
                        skill.slug,
                        skill.name,
                        skill.description,
                        skill.execution_profile,
                        skill.content_hash,
                        evidence.plan(),
                    ],
                )
    raise conversation_not_found()


async def approved_step(db: AsyncSession, ctx: OrgContext, link, kind: str) -> MoldyStep | None:
    from app.config import settings
    from app.feature_settings import MOLDY_MAIN, effective_setting

    if (
        not settings.conversation_gate_web_enabled
        or (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True
    ):
        return None
    if link.link_status != "active" or link.delegated_by != ctx.user_id or link.required:
        return None
    key = link.mcp_tool_id if kind == "mcp_tool" else link.skill_id
    record = await db.scalar(links(ctx, link.agent_id, kind, key))
    if not record:
        return None
    try:
        return record if record.target_version == await version(db, ctx, kind, key) else None
    except AppError:
        return None


async def research_skills(db: AsyncSession, ctx: OrgContext, agent_id: UUID) -> bool:
    from app.authz.conversation_agent_checks import current_authz
    from app.authz.skill_access import authorize_skill
    from app.models.skill import AgentSkillLink

    rows = await db.scalars(
        select(AgentSkillLink)
        .where(AgentSkillLink.agent_id == agent_id)
        .execution_options(populate_existing=True)
    )
    for link in rows:
        if (
            link.config
            or not link.skill
            or link.skill.kind != "text"
            or link.skill.execution_profile
            or link.skill.credential_requirements
            or not await approved_step(db, ctx, link, "skill")
        ):
            return False
        await authorize_skill(db, current_authz(), ctx, link.skill_id, "can_use")
    return True


async def attached(db: AsyncSession, ctx: OrgContext, link, kind: str) -> bool:
    return (await approved_step(db, ctx, link, kind)) is not None


async def permits_dispatch(context) -> bool:
    from app.approvals import emergency
    from app.authz.conversation_agent_checks import require_agent_run
    from app.authz.private_actor import require_private_actor
    from app.database import tenant_session
    from app.models.agent import Agent
    from app.models.mcp_tool import AgentMcpToolLink

    if not (
        context.agent_id
        and context.org_id
        and context.user_id
        and context.tool_id
        and context.server_id
    ):
        return False
    ctx = OrgContext(tenant_id=context.tenant_id, org_id=context.org_id, user_id=context.user_id)
    key = UUID(context.tool_id)
    async with tenant_session(ctx, maker=emergency.async_session) as db:
        await require_private_actor(db, ctx)
        await require_agent_run(ctx, context.agent_id)
        link = await db.scalar(
            select(AgentMcpToolLink)
            .join(Agent, Agent.id == AgentMcpToolLink.agent_id)
            .join(McpTool, McpTool.id == AgentMcpToolLink.mcp_tool_id)
            .where(
                private_scope_predicate(Agent, ctx),
                Agent.id == context.agent_id,
                Agent.is_moldy_managed.is_(True),
                Agent.status == "active",
                Agent.archived_at.is_(None),
                McpTool.id == key,
                McpTool.server_id == UUID(context.server_id),
                McpTool.name == context.tool_name,
            )
        )
        if not link:
            return False
        current = await approved_step(db, ctx, link, "mcp_tool")
        return bool(current and str(current.id) == context.moldy_connection)
