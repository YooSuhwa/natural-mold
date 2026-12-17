"""Read-only editor projection. No run, grant, token refresh or remote MCP discovery."""

from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import attributes, joinedload

from app.agent_runtime.basic_tools import calendar_prompt
from app.agent_runtime.identity import make_agent_runtime_name
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.config import settings
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool
from app.schemas.prompt_preview import PreviewInput, PreviewOutput
from app.services.agent_binding_service import _validate_agent_binding_ids
from app.services.dependency_graph import check_children
from app.services.tenants.versioning import utc_timestamp
from app.services.tool_manifest_preview import tool_manifest_preview


async def preview(
    db: AsyncSession, authz: AuthzService, ctx: OrgContext, body: PreviewInput, saved: Agent | None
) -> PreviewOutput:
    draft = body.draft
    if draft.sub_agent_ids and saved:
        await check_children(db, ctx, saved.id, draft.sub_agent_ids)
    await _validate_agent_binding_ids(db, draft, ctx, current=saved)
    version = utc_timestamp(saved.updated_at).isoformat() if saved else None
    author = (
        draft.system_prompt
        if draft.system_prompt is not None
        else (saved.system_prompt if saved else "")
    )
    target_id = saved.id if saved else uuid4()
    agent = Agent(
        id=target_id,
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        user_id=saved.user_id if saved else ctx.user_id,
        name="preview",
        status="active",
        system_prompt=author,
        runtime_profile=AGENT_RUNTIME_PROFILE_STANDARD,
        runtime_name=saved.runtime_name if saved else make_agent_runtime_name(target_id),
        identity_mode=draft.identity_mode or (saved.identity_mode if saved else "per_user"),
        runtime_policy=draft.runtime_policy.model_dump(mode="json")
        if draft.runtime_policy
        else (saved.runtime_policy if saved else None),
        model_id=draft.model_id or (saved.model_id if saved else None),
    )
    if saved:
        attributes.set_committed_value(agent, "llm_credential", saved.llm_credential)
        agent.llm_credential_id = saved.llm_credential_id
    warnings = []
    excluded = []
    for kind, model, relation, options in (
        ("tool", Tool, AgentToolLink, [joinedload(Tool.credential)]),
        (
            "mcp_tool",
            McpTool,
            AgentMcpToolLink,
            [joinedload(McpTool.server).joinedload(McpServer.credential)],
        ),
        ("skill", Skill, AgentSkillLink, []),
    ):
        attr = kind + "_links"
        previous = {getattr(link, kind + "_id"): link for link in getattr(saved, attr, [])}
        ids = getattr(draft, kind + "_ids")
        links = []
        for rid in dict.fromkeys(ids if ids is not None else previous):
            old = previous.get(rid)
            resource = getattr(old, kind) if old else await db.get(model, rid, options=options)
            if not resource or (old and old.link_status != "active"):
                excluded.append({"reason": "connection_unavailable"})
                continue
            required = (
                rid in draft.required_link_ids
                if draft.required_link_ids is not None
                else bool(old and old.required)
            )
            link = relation(
                agent_id=agent.id,
                delegated_by=old.delegated_by if old else ctx.user_id,
                link_status="active",
                required=required,
                **{kind + "_id": rid},
            )
            attributes.set_committed_value(link, kind, resource)
            links.append(link)
        attributes.set_committed_value(agent, attr, links)
    children = saved.sub_agent_links if saved else []
    if draft.sub_agent_ids is not None:
        children = [link for link in children if link.sub_agent_id in draft.sub_agent_ids]
        if len(children) != len(draft.sub_agent_ids):
            warnings.append("delegation_estimated")
    attributes.set_committed_value(agent, "sub_agent_links", children)
    if not agent.model_id:
        warnings.append("missing_model")
    if body.context.entry != "chat":
        warnings.append("identity_changed")
    if body.context.research_mode:
        excluded.append({"reason": "research_unavailable"})
    if "## Tool Guidelines" in author:
        warnings.append("saved_guidance")
    blocks = [{"origin": "author", "text": author}]
    if settings.basic_tools_v2 and body.context.entry == "chat":
        from app.models.organization import Tenant
        from app.services.tool_request_plan import calendar_zone
        from app.tenancy.limit_usage import company_timezone

        tenant = await db.get_one(Tenant, ctx.tenant_id)
        context = body.context
        zone = context.timezone
        browser = (
            zone if "timezone" in context.model_fields_set else db.info.get("browser_timezone")
        )
        zone = await calendar_zone(
            db, ctx.user_id, ctx.org_id, browser, company_timezone(tenant.settings).key
        )
        blocks.append(
            {"origin": "calendar", "text": calendar_prompt(zone, not settings.calculator_disabled)}
        )
    names: list[str] = []
    block = await tool_manifest_preview(db, agent, ctx, authz, names=names)
    if block:
        blocks.append({"origin": "tools", "text": block})
    estimate = sum(len(row["text"].encode("utf-8")) for row in blocks) + sum(len(n) for n in names)
    return PreviewOutput(
        version=version,
        blocks=blocks,
        tools=[{"key": n, "exposure": "direct"} for n in names],
        excluded=excluded,
        warnings=warnings,
        estimated_tokens=(estimate + 2) // 3,
    )
