"""Agent runtime context assembly (single-path, greenfield).

BE-S1 split from ``app.services.chat_service`` — pure move, no behavior
change. The public shape (``get_agent_with_tools``, ``build_tools_config``,
``build_effective_prompt``, ``build_agent_skills``) is re-exported by the
``chat_service`` facade for the trigger executor and conversations router.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, joinedload, selectinload

from app.agent_runtime.identity import AgentRunIdentity, AgentRunSource
from app.agent_runtime.mcp_auth_context import mcp_auth_fields
from app.agent_runtime.room_resource_connections import room_connection_fields
from app.approvals.attached import agent_skills, asks_first
from app.authz import tool_blocks
from app.authz.org_context import OrgContext
from app.authz.organization_execution_locks import execution_conversation_predicate
from app.authz.private_actor import require_private_actor
from app.authz.registration_state import registered
from app.authz.run_agent_loader import attach_shared_conversation_agent
from app.authz.run_agent_scope import require_runnable_agent
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.authz.runtime_capability_scope import (
    require_agent_capabilities,
)
from app.authz.scoping import private_scope_predicate, private_scoped
from app.authz.service import AuthzService
from app.chat_recovery.identity import CONNECTION_REVISION
from app.credentials import connection_requirements as requirements
from app.credentials.run_resolution import RunCredentialResolver
from app.credentials.run_subject import subject_for_agent
from app.guardrails.policy import resolve_tool_risk
from app.guardrails.tool_risk import ToolRiskPolicy, hides_stand_in
from app.mcp import review
from app.mcp.apps import normalize_tool_ui_meta, tool_allows_visibility
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink, Tool
from app.outbound.destination import destination_config
from app.tool_gateway.borrowed_keys import borrowed_key
from app.tool_gateway.registry import link_fields, runtime_name, stored_name
from app.tools.keys import default_config, ref_from_config
from app.tools.risk import risk_from_tool_config

logger = logging.getLogger(__name__)


def _agent_runtime_load_options() -> list[Any]:
    resources = [
        joinedload(Agent.model),
        joinedload(Agent.llm_credential),
        selectinload(Agent.tool_links).joinedload(AgentToolLink.tool).joinedload(Tool.credential),
        selectinload(Agent.mcp_tool_links)
        .joinedload(AgentMcpToolLink.mcp_tool)
        .joinedload(McpTool.server)
        .joinedload(McpServer.credential),
        selectinload(Agent.skill_links).joinedload(AgentSkillLink.skill),
    ]
    return [
        *resources,
        selectinload(Agent.sub_agent_links)
        .joinedload(AgentSubAgentLink.sub_agent)
        .options(*resources),
    ]


async def get_owned_conversation_with_agent(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> Conversation | None:
    """Load the private conversation, its agent, and the one-hop runtime resources.

    Returns ``None`` when the conversation doesn't exist *or* belongs to
    another user — caller should map both to a single 404 (rules/security.md
    enumeration oracle, ``get_owned_conversation`` 와 동일 contract).
    """
    with db.no_autoflush:
        await require_private_actor(db, context)
        result = await db.execute(
            select(Conversation)
            .where(Conversation.id == conversation_id, execution_conversation_predicate(context))
            .outerjoin(
                Agent,
                and_(Conversation.agent_id == Agent.id, private_scope_predicate(Agent, context)),
            )
            .execution_options(populate_existing=True)
            .options(
                contains_eager(Conversation.agent).options(
                    *_agent_runtime_load_options(),
                )
            )
        )
        conv = result.unique().scalar_one_or_none()
    await attach_shared_conversation_agent(db, conv, context, _agent_runtime_load_options)
    return conv


async def get_agent_with_tools(
    db: AsyncSession, agent_id: uuid.UUID, context: OrgContext
) -> Agent | None:
    """Load agent with everything needed by the runtime in one round-trip.

    Eager-loads:
    - ``Agent.model`` (no provider join — ``llm_providers`` is retired)
    - ``Agent.tool_links → tool → credential`` (single FK path)
    - ``Agent.skill_links → skill``

    The legacy per-user "default connection map" prefetch is gone: every tool
    row owns its own ``credential_id``. The trigger executor and conversations
    router both call this helper, so prefetch is consistent across the two
    callers (closing the M11 ``trigger_executor.py`` prefetch-skew bug).
    """

    with db.no_autoflush:
        await require_private_actor(db, context)
        result = await db.execute(
            private_scoped(select(Agent).where(Agent.id == agent_id), Agent, context)
            .execution_options(populate_existing=True, autoflush=False)
            .options(*_agent_runtime_load_options())
        )
        return result.scalar_one_or_none()


def build_effective_prompt(agent: Agent) -> str:
    """Build system prompt — skill bodies are injected by deepagents middleware."""

    return agent.system_prompt


def build_agent_skills(
    agent: Agent, context: OrgContext, plan: RuntimeAccessPlan | None = None
) -> list[dict[str, Any]]:
    """Forward the agent's skill links (``plan``: the ones it allows) to the runtime."""

    if plan is None:
        require_agent_capabilities(agent, context)
    links = agent.skill_links if plan is None else plan.skill_links
    return sorted(agent_skills(agent, links), key=lambda skill: str(skill["slug"]))


async def build_tools_config(
    agent: Agent,
    *,
    context: OrgContext,
    db: AsyncSession | None = None,
    conversation_id: str | None = None,
    identity: AgentRunIdentity | None = None,
    read_only: bool = False,
    authz: AuthzService | None = None,
    plan: RuntimeAccessPlan | None = None,
    skipped: list[dict[str, Any]] | None = None,
    preview: bool = False,
) -> list[dict[str, Any]]:
    """Build the runtime tools_config list for an agent.

    Every entry exposes the registry ``definition_key``, the user-supplied
    ``parameters`` and the decrypted ``credentials`` resolved by
    ``RunCredentialResolver`` (11.3, F-05): ``shared`` resources use their owner's
    credential, ``per_user`` resources the run account's connection (caller for
    caller-identity runs, owner for fixed runs). ``read_only`` (response masking)
    resolves without decisions, errors for missing connections or OAuth refresh.
    MCP tool links are emitted in the executor's ``mcp_server_url`` shape. ``plan``
    (``prepare_authorized_runtime``, F-06) already decided the agent and its links.
    With the connection card flag an optional link (readiness ``required``, one MCP server
    is required when any of its links is) whose connection is missing or broken is left
    out and its requirement appended to ``skipped``; with the runtime flag a left-out MCP
    server's item also offers a connection substitute for each of its tools with an
    approved input schema the model sees, unless the company's tool policy switches the
    tool off or blocks it (3-4, ``connection_requirements.SUBSTITUTE_KEY``). A left-out tool
    of Moldy's own is offered the same way, by its config without a connection. Only a chat
    run offers one: a person in the conversation answers its card, while an Agent API
    call, a channel, a schedule, a workflow step or a subagent has nobody to answer it,
    so their notice stays as 1-1 made it. ``preview`` (with ``read_only``, the settings
    preview of the tool information block, 4-4) leaves out and offers substitutes for the
    optional links a run would leave out, still resolving read-only.
    """

    if plan is None:
        await require_runnable_agent(agent, context, identity, authz)
    subject = subject_for_agent(agent, context, identity, read_only=read_only)
    decided = plan.decided if plan is not None else frozenset()
    resolver = RunCredentialResolver(db, subject, authz, decided=decided, preview=preview)
    configs: list[dict[str, Any]] = []
    runtime_actor_user_id = (
        identity.caller_user_id or identity.agent_owner_user_id
        if identity is not None
        else agent.user_id
    )
    actor = {
        "user_id": str(runtime_actor_user_id),
        "tenant_id": str(context.tenant_id),
        "agent_id": str(agent.id),
        "credential_subject_user_id": str(subject.account_user_id),
    }

    from app.authz.execution_mode import available
    from app.authz.tool_definitions import DefinitionPin
    from app.tools.tiers import mcp_tier, read_ahead, tool_tier

    pin_tools = available(context.tenant_id, context.org_id) and not preview
    tool_links = list(plan.tool_links if plan is not None else agent.tool_links)
    mcp_links = list(plan.mcp_tool_links if plan is not None else agent.mcp_tool_links)
    await read_ahead([*(link.tool for link in tool_links), *(link.mcp_tool for link in mcp_links)])

    def execution_fields(resolved: Any) -> dict[str, str]:
        from app.authz.execution_mode import available

        fields: dict[str, str] = {}
        if profile_id := getattr(resolved, "profile_id", None):
            fields["profile_id"] = str(profile_id)
        revision = getattr(resolved, "execution_revision", None)
        if revision and available(context.tenant_id, context.org_id):
            fields["execution_credential_revision"] = revision
            fields["execution_credential_mode"] = resolved.mode
        return fields

    def required(kind: str, target: Any, declared: bool) -> bool:
        if plan is None:
            return bool(declared)
        return plan.required_of(kind, target, declared)

    left_out: dict[str, dict[str, Any]] = {}
    for link in tool_links:
        tool = link.tool
        if tool is None or not tool.enabled or not registered(tool):
            continue
        resolved = await resolver.tool(tool, required=required("tool", link.tool_id, link.required))
        connection = execution_fields(resolved)
        if (
            tool.definition_key == "http_request"
            and resolved
            and resolved.definition_key
            and resolved.definition_key != (tool.parameters or {}).get("_credential_definition_key")
        ):
            connection["credential_definition_key"] = resolved.definition_key
        config = {
            **(
                DefinitionPin.function(context.tenant_id, tool, link.required).fields()
                if pin_tools
                else {}
            ),
            **link_fields(link),
            "tool_id": str(tool.id),
            **({"pinned": True} if link.pinned else {}),
            **({"search_text": tool.search_text} if tool.search_text else {}),
            "definition_key": tool.definition_key,
            "name": tool.name,
            "description": tool.description,
            "parameters": dict(tool.parameters or {}),
            "org_id": str(context.org_id),
            "scope_user_id": str(context.user_id),
            "credentials": resolved.values.reveal() if resolved else None,
            "credential_id": str(resolved.credential_id) if resolved else None,
            "credential_destination": destination_config(resolved, identity, agent.user_id),
            **(
                {CONNECTION_REVISION: resolved.connection_revision}
                if resolved and resolved.connection_revision
                else {}
            ),
            **connection,
            **borrowed_key(context.user_id, resolved, tool.user_id or context.user_id),
            **room_connection_fields(context, tool, resolved),
            **default_config(tool.approval_default),
            **tool_tier(tool).config(),
            **asks_first(agent, link, tool),
            **actor,
        }
        if resolver.skipped_resource("tool", tool.id):
            left_out[str(tool.id)] = config
        else:
            configs.append(config)

    blocked = (
        await tool_blocks.blocked_tool_ids(
            db,
            context.org_id,
            runtime_actor_user_id,
            [link.mcp_tool.id for link in mcp_links if link.mcp_tool is not None],
        )
        if db is not None
        else set()
    )
    links: dict[str, list[str]] = {}
    server_required: dict[Any, bool] = {}
    usable: list[Any] = []
    for mcp_link in mcp_links:
        mcp_tool = mcp_link.mcp_tool
        if mcp_tool is None or not review.is_usable(mcp_tool) or mcp_tool.server is None:
            continue
        if mcp_tool.id in blocked:
            continue
        server = mcp_tool.server
        if not registered(server):
            continue
        links.setdefault(str(server.id), []).append(mcp_tool.name)
        server_required[server.id] = server_required.get(server.id, False) or required(
            "mcp_tool", mcp_link.mcp_tool_id, mcp_link.required
        )
        usable.append(mcp_tool)
    mcp_link_of = {link.mcp_tool_id: link for link in mcp_links}
    for mcp_tool in usable:
        server = mcp_tool.server
        resolution = await resolver.mcp(
            server,
            required=server_required[server.id],
            tool_names=links[str(server.id)],
        )
        if resolution is None or _app_only(mcp_tool):
            continue
        configs.append(
            {
                **(
                    DefinitionPin.mcp(
                        context.tenant_id, mcp_tool, server, mcp_link_of[mcp_tool.id].required
                    ).fields()
                    if pin_tools
                    else {}
                ),
                **link_fields(mcp_link_of[mcp_tool.id]),
                "tool_id": f"mcp:{mcp_tool.id}",
                **({"pinned": True} if mcp_link_of[mcp_tool.id].pinned else {}),
                **({"search_text": mcp_tool.search_text} if mcp_tool.search_text else {}),
                "definition_key": "mcp",
                "name": mcp_tool.name,
                "description": mcp_tool.description,
                "parameters": {},
                "mcp_server_url": server.url,
                "mcp_server_transport": server.transport,
                "mcp_server_id": str(server.id),
                "mcp_server_name": server.name,
                "mcp_call_timeout_seconds": server.call_timeout_seconds,
                "mcp_tool_id": str(mcp_tool.id),
                "mcp_tool_name": mcp_tool.name,
                "mcp_approved_definition": review.runtime_definition(mcp_tool),
                "mcp_reviewed_fingerprint": mcp_tool.approved_fingerprint,
                **default_config(mcp_tool.approval_default, server.approval_default),
                **mcp_tier(mcp_tool, server).config(),
                **asks_first(agent, mcp_link_of[mcp_tool.id], server),
                "org_id": str(context.org_id),
                "mcp_transport_headers": resolution.headers,
                "credentials": resolution.credentials,
                **mcp_auth_fields(server, resolution.resolved, runtime_actor_user_id, identity),
                **(
                    {CONNECTION_REVISION: resolution.resolved.connection_revision}
                    if resolution.resolved and resolution.resolved.connection_revision
                    else {}
                ),
                **execution_fields(resolution.resolved),
                **borrowed_key(context.user_id, resolution.resolved, server.user_id),
                **room_connection_fields(context, server, resolution.resolved),
                "credential_destination": destination_config(
                    resolution.resolved, identity, agent.user_id
                ),
                "conversation_id": conversation_id,
                **actor,
            }
        )

    resolver.raise_missing(links)
    from app.authz.room_execution_context import RoomExecutionContext

    if (
        db is not None
        and identity is not None
        and identity.source == AgentRunSource.CHAT
        and not isinstance(context, RoomExecutionContext)
        and (not resolver.read_only or resolver.preview)
        and identity.caller_user_id == context.user_id == subject.account_user_id
    ):
        from app.tool_gateway.provider_catalog import provider_configs

        configs.extend(await provider_configs(db, context, agent.id, conversation_id))
    if skipped is not None:
        items = resolver.skipped
        if (
            db is not None
            and (not resolver.read_only or resolver.preview)
            and requirements.runtime_enabled()
            and identity is not None
            and identity.source == AgentRunSource.CHAT
            and any(
                requirements.substitutable(item) or requirements.substitutable(item, "tool")
                for item in items
            )
        ):
            from app.agent_runtime.mcp_tool_loader import hidden_builtin, substitute_taken_names

            company = await resolve_tool_risk(db, context.tenant_id, agent.runtime_profile)
            taken = substitute_taken_names(configs)
            offered = {
                tool_id: config
                for tool_id, config in left_out.items()
                if not isinstance(context, RoomExecutionContext)
                and runtime_name(config) not in taken
                and not hidden_builtin(config, company)
            }
            taken |= {runtime_name(config) for config in offered.values()}
            items = _with_substitutes(items, usable, company, taken, mcp_link_of)
            items = [requirements.offer_builtin(item, offered) for item in items]
        skipped.extend(items)
    return configs


def _app_only(mcp_tool: Any) -> bool:
    """An MCP Apps tool its reviewed metadata shows only to the app: a run hides it from the
    model, so the settings preview (4-4) does not list it either."""
    meta = normalize_tool_ui_meta(mcp_tool.metadata_json)
    return meta is not None and not tool_allows_visibility(meta, "model")


def _with_substitutes(
    items: list[dict[str, Any]],
    usable: list[Any],
    company: ToolRiskPolicy | None,
    taken: frozenset[str],
    links: dict[uuid.UUID, AgentMcpToolLink] | None = None,
) -> list[dict[str, Any]]:
    """``items`` with the substitute offer of each left-out MCP server (3-4): its tools whose
    approved definition has an input schema, named as the run names them when connected.
    A tool without one gets no substitute (its input schema is never guessed), and neither
    does an MCP Apps tool its reviewed metadata shows only to the app, or a tool the
    ``company`` policy switches off or blocks: the connected run hides both from the model
    too. The policy judges the tool by the ref and risk level it has when connected, and the
    offer keeps that level for the run's own policy (``mcp_tool_loader.substitute_configs``).
    Nor is a substitute the policy itself would hide offered (it has no ref or level of its
    own: ``hides_stand_in``), or one whose name another tool of the run has (``taken``):
    the model could never call it, so the notice keeps the tool."""
    names: dict[str, str] = {}
    offers: dict[str, dict[str, dict[str, Any]]] = {}
    for mcp_tool in usable:
        fields = link_fields(links.get(mcp_tool.id)) if links else {}
        name = stored_name(fields) or mcp_tool.name
        if name in taken:
            continue
        meta = normalize_tool_ui_meta(mcp_tool.metadata_json)
        if meta is not None and not tool_allows_visibility(meta, "model"):
            continue
        definition = review.approved_definition(mcp_tool)
        schema = definition.get("input_schema") if definition is not None else None
        if not isinstance(schema, dict) or not schema:
            continue
        server = mcp_tool.server
        annotations = definition.get("annotations") if definition is not None else None
        connected = {
            "definition_key": "mcp",
            "name": mcp_tool.name,
            "description": mcp_tool.description,
            "mcp_server_url": server.url,
            "mcp_server_id": str(server.id),
            "mcp_server_name": server.name,
            "mcp_tool_id": str(mcp_tool.id),
            "mcp_tool_name": mcp_tool.name,
            "mcp_tool_metadata": dict(annotations) if isinstance(annotations, dict) else None,
        }
        level = risk_from_tool_config(connected).risk_level
        if company is not None and hides_stand_in(
            company, ref_from_config({**connected, **fields}, name=name), level
        ):
            continue
        names[str(server.id)] = server.name
        offers.setdefault(str(server.id), {})[str(mcp_tool.id)] = {
            **fields,
            "mcp_tool_id": str(mcp_tool.id),
            "mcp_tool_name": mcp_tool.name,
            "mcp_reviewed_fingerprint": mcp_tool.approved_fingerprint,
            "mcp_approved_definition": definition,
            "mcp_risk_level": level.value,
            **({"pinned": True} if links and links[mcp_tool.id].pinned else {}),
            **({"search_text": mcp_tool.search_text} if mcp_tool.search_text else {}),
        }
    out: list[dict[str, Any]] = []
    for item in items:
        resource = item.get("resource") or {}
        server_id = str(resource.get("id")) if resource.get("type") == "mcp_server" else ""
        tools = list(offers.get(server_id, {}).values())
        out.append(requirements.offer_substitutes(item, names.get(server_id, ""), tools))
    return out
