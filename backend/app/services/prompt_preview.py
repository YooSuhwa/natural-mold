"""Read-only editor projection. No run, grant, token refresh or remote MCP discovery."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import attributes, joinedload

from app.agent_runtime.basic_tools import basic_tools_scope
from app.agent_runtime.identity import make_agent_runtime_name
from app.agent_runtime.runtime.instructions import CHAT_HEADING, COMMON, split_layers
from app.agent_runtime.tool_manifest_text import SERVICES
from app.authz.agent_access import is_owner
from app.authz.execution_mode import available, enroll_new_chat
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.model_middleware import PLACEHOLDER_GUIDANCE
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool
from app.schemas.prompt_preview import BlockOrigin, PreviewBlock, PreviewInput, PreviewOutput
from app.services.agent_binding_service import _validate_agent_binding_ids
from app.services.agent_update_service import newly_linked
from app.services.dependency_graph import check_children
from app.services.tenants.versioning import utc_timestamp
from app.services.tool_manifest_preview import run_preview

_SECTIONS: Final[Mapping[str, BlockOrigin]] = {
    "## 공통 규칙": "rules",
    "## 파일": "files",
    "## 스킬": "skills",
    "## 확인하지 못한 스킬": "unchecked_skills",
    SERVICES: "tools",
    "## 기억": "memory",
    "## Team tasks": "team",
    PLACEHOLDER_GUIDANCE: "privacy",
    CHAT_HEADING: "chat",
}


def system_blocks(system: str) -> list[PreviewBlock]:
    """``system`` cut at the sections that Moldy writes. The blocks that have text join back into
    it with a blank line between them. An agent's own prompt and the person's profile are a block
    each, whatever headings they hold."""
    fixed, *chat = split_layers(system)
    rules = fixed.rindex(COMMON)
    sections = fixed[rules:].split("\n\n")
    facts, *profile = chat[0].removeprefix("\n\n").split("\n\n", 1) if chat else [""]
    return [
        PreviewBlock(origin="author", text=fixed[:rules].removesuffix("\n\n")),
        *(
            PreviewBlock(origin=_SECTIONS.get(text.split("\n", 1)[0], "other"), text=text)
            for text in [*sections, facts]
            if text
        ),
        *(PreviewBlock(origin="profile", text=text) for text in profile),
    ]


async def preview(
    db: AsyncSession,
    authz: AuthzService,
    ctx: OrgContext,
    body: PreviewInput,
    saved: Agent | None,
    *,
    hidden: bool = False,
) -> PreviewOutput:
    """``hidden``: ``saved`` has links that the person may not see, which were taken out of it."""
    draft = body.draft
    if draft.sub_agent_ids and saved:
        with db.no_autoflush:
            await check_children(db, ctx, saved.id, draft.sub_agent_ids)
    asked = draft if saved is None or is_owner(saved, ctx) else newly_linked(draft, saved)
    await _validate_agent_binding_ids(db, asked, ctx, current=saved)
    version = utc_timestamp(saved.updated_at).isoformat() if saved else None
    author = (
        draft.system_prompt
        if draft.system_prompt is not None
        else (saved.system_prompt if saved else "")
    )
    target_id = saved.id if saved else uuid4()
    cleared = "runtime_policy" in draft.model_fields_set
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
        else (saved.runtime_policy if saved and not cleared else None),
        model_id=draft.model_id or (saved.model_id if saved else None),
        model_params=draft.model_params
        if draft.model_params is not None
        else (saved.model_params if saved else None),
        model_fallback_list=[str(key) for key in draft.model_fallback_ids]
        if draft.model_fallback_ids is not None
        else (saved.model_fallback_list if saved else None),
        middleware_configs=[row.model_dump(mode="json") for row in draft.middleware_configs]
        if draft.middleware_configs is not None
        else (saved.middleware_configs if saved else None),
    )
    if saved:
        attributes.set_committed_value(agent, "llm_credential", saved.llm_credential)
        agent.llm_credential_id = saved.llm_credential_id
    warnings = []
    excluded = [{"reason": "hidden"}] if hidden else []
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
        pins = getattr(draft, f"pinned_{kind}_ids", None)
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
            if isinstance(link, AgentToolLink | AgentMcpToolLink):
                link.pinned = rid in pins if pins is not None else bool(old and old.pinned)
                if old:
                    link.call_name = old.call_name
                    link.call_aliases = old.call_aliases
            attributes.set_committed_value(link, kind, resource)
            links.append(link)
        attributes.set_committed_value(agent, attr, links)
    from app.tool_gateway.link_names import assign_tool_names

    if saved is None or draft.tool_ids is not None or draft.mcp_tool_ids is not None:
        await assign_tool_names(
            db, target_id if saved else None, agent.tool_links, agent.mcp_tool_links
        )
    from app.models.agent_subagent import AgentSubAgentLink
    from app.services.chat.run_agents import get_run_agent_with_tools

    previous_children = {link.sub_agent_id: link for link in saved.sub_agent_links} if saved else {}
    children = []
    ids, reloaded = draft.sub_agent_ids, asked.sub_agent_ids or ()
    for rid in dict.fromkeys(ids if ids is not None else previous_children):
        prior = previous_children.get(rid)
        child = (
            prior.sub_agent
            if prior and rid not in reloaded
            else await get_run_agent_with_tools(db, rid, ctx)
        )
        if not child or (prior and prior.link_status != "active"):
            excluded.append({"reason": "connection_unavailable"})
            continue
        child_link = AgentSubAgentLink(
            parent_agent_id=agent.id,
            sub_agent_id=rid,
            position=len(children),
            link_status="active",
            delegated_by=prior.delegated_by if prior else ctx.user_id,
            required=rid in draft.required_link_ids
            if draft.required_link_ids is not None
            else bool(prior and prior.required),
        )
        attributes.set_committed_value(child_link, "sub_agent", child)
        children.append(child_link)
    if children:
        warnings.append("delegation_estimated")
    attributes.set_committed_value(agent, "sub_agent_links", children)
    if not agent.model_id:
        warnings.append("missing_model")
    if body.context.entry != "chat":
        warnings.append("identity_changed")
    if body.context.research_mode:
        excluded.append({"reason": "research_unavailable"})
    if any(row.get("type") == "llm_tool_selector" for row in agent.middleware_configs or ()):
        warnings.append("tools_selected")
    if "## Tool Guidelines" in author:
        warnings.append("saved_guidance")
    trigger = body.context.entry == "trigger"
    calendar = None
    if settings.basic_tools_v2 and (
        trigger or (available(ctx.tenant_id, ctx.org_id) and await enroll_new_chat(db, ctx))
    ):
        from app.models.organization import Tenant
        from app.services.tool_request_plan import calendar_zone
        from app.tenancy.limit_usage import company_timezone

        tenant = await db.get_one(Tenant, ctx.tenant_id)
        context = body.context
        zone = context.timezone
        browser = (
            zone if "timezone" in context.model_fields_set else db.info.get("browser_timezone")
        )
        if trigger:
            zone = zone if "timezone" in context.model_fields_set else "Asia/Seoul"
        else:
            zone = await calendar_zone(
                db, ctx.user_id, ctx.org_id, browser, company_timezone(tenant.settings).key
            )
        calendar = {
            "basic_tools_v2": [
                str(target_id),
                datetime.now(UTC).isoformat(),
                zone,
                not settings.calculator_disabled,
                *(["scheduled"] if trigger else []),
            ]
        }
    with basic_tools_scope(calendar):
        run = await run_preview(
            db,
            agent,
            ctx,
            authz,
            saved=saved is not None,
            trigger=trigger,
            excluded=excluded,
        )
    if run and run.searched:
        warnings.append("tools_searched")
    blocks = system_blocks(run.system) if run else [PreviewBlock(origin="author", text=author)]
    if run and run.added:
        blocks.append(PreviewBlock(origin="other", text=run.added))
    tools = run.tools if run else []
    estimate = sum(len(row.text.encode("utf-8")) for row in blocks) + sum(
        len(tool["name"]) for tool in tools
    )
    return PreviewOutput(
        version=version,
        blocks=blocks,
        tools=tools,
        excluded=excluded,
        warnings=warnings,
        estimated_tokens=(estimate + 2) // 3,
    )
