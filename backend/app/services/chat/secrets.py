"""Conversation secret collection + tool-call redaction.

BE-S1 split from ``app.services.chat_service`` — pure move, no behavior
change. Shared by the read/poll endpoints (GET /messages, thread state,
share render) per the ADR-021 C2 lightweight-collector contract.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    LLMCredentialRequiredError,
    goes_to_another_provider,
    resolve_llm_api_key_for_agent,
    usable_chat_key,
)
from app.agent_runtime.identity import (
    AgentRunIdentity,
    AgentRunSource,
    derive_child_agent_run_identity,
    resolve_agent_run_identity,
)
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.run_secrets import collect_secret_values, collect_url_userinfo
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.run_agent_scope import masking_scope
from app.authz.runtime_access_planner import (
    require_legacy_runtime_tree,
    runtime_access_enforced,
)
from app.authz.scoping import org_scoped
from app.credentials.boundary import ResolvedCredential
from app.credentials.run_resolution import RunCredentialResolver
from app.credentials.run_subject import subject_for_agent
from app.error_codes import conversation_keys_unavailable
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.mcp_server import McpServer
from app.models.tool import Tool
from app.schemas.conversation import MessageResponse
from app.services.chat.runtime_context import _agent_runtime_load_options
from app.tool_gateway.borrowed_keys import login_pair, settings_keys

logger = logging.getLogger(__name__)


async def collect_conversation_secret_values(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
) -> set[str]:
    """ADR-021 C2 — gather the conversation agent's plaintext secrets.

    Read/poll endpoints (GET /messages, GET /threads/{id}/state, share-link
    render) run *outside* any agent run, so the run-scoped redaction ContextVar
    is never set. This is the single LIGHTWEIGHT collector those paths share to
    rebuild the eager secret set (LLM ``api_key`` + each tool config's plaintext
    ``credentials`` + MCP transport headers + base_url/url userinfo) and pass it
    explicitly to ``redact_protocol_data``.

    Deliberately does NOT use ``resolve_agent_context``: that is full run-prep
    cost on a polling endpoint (ADR-021 review #1). One ``select(Agent)`` with the
    runtime eager-load chain + ``RunCredentialResolver`` is the correct weight
    here. Subagents count: their tool results are in the same conversation.
    Best-effort for the reader's own keys: a missing agent / model / credential
    degrades to heuristics-only. A tool key of someone else that cannot be read
    refuses the read (``CONVERSATION_KEYS_UNAVAILABLE``).
    """

    conversation = await require_private_conversation(db, conversation.id, context)
    secrets: set[str] = set()
    agent_id = getattr(conversation, "agent_id", None)
    if agent_id is None:
        return secrets
    try:
        agent = await _load_masked_agent(db, agent_id, context)
    except Exception as error:
        if runtime_access_enforced():
            raise conversation_keys_unavailable() from error
        logger.debug("secret-collect agent load failed for %s", conversation.id, exc_info=True)
        return secrets
    if agent is None:
        return secrets
    identity = _chat_identity(agent, context)
    if await _masked_scope(agent, context, identity) is None:
        return secrets
    for node, account in _run_tree(agent, context, identity):
        secrets |= await _tool_secrets(db, node, context, account)
        secrets |= await _model_secrets(db, node, context, account)
    return secrets


def _run_tree(
    agent: Agent, context: OrgContext, identity: AgentRunIdentity
) -> list[tuple[Agent, AgentRunIdentity]]:
    """The agent and its subagents, each with the identity its run resolves keys for."""
    children = [link.sub_agent for link in agent.sub_agent_links if link.sub_agent is not None]
    if any((c.org_id, c.tenant_id) != (context.org_id, context.tenant_id) for c in children):
        raise conversation_keys_unavailable()
    return [
        (agent, identity),
        *((child, derive_child_agent_run_identity(identity, child)) for child in children),
    ]


async def _tool_secrets(
    db: AsyncSession, agent: Agent, context: OrgContext, identity: AgentRunIdentity
) -> set[str]:
    """What the agent's tools and MCP servers are called with. Links the run leaves out
    (revoked, switched off) count: earlier answers may hold their keys. The reader's own key
    that cannot be opened is skipped; anyone else's refuses the read where permissions are
    enforced."""
    resolver = RunCredentialResolver(
        db, subject_for_agent(agent, context, identity, read_only=True)
    )
    servers = {
        link.mcp_tool.server.id: link.mcp_tool.server
        for link in agent.mcp_tool_links
        if link.mcp_tool is not None and link.mcp_tool.server is not None
    }
    tools = [link.tool for link in agent.tool_links if link.tool is not None]
    secrets: set[str] = set()
    for row in [*tools, *servers.values()]:
        resolved: ResolvedCredential | None = None
        lent = not row.is_system and row.user_id != context.user_id
        try:
            if lent:
                typed = row.url if isinstance(row, McpServer) else row.parameters
                secrets |= settings_keys(typed)
            if isinstance(row, McpServer):
                collect_url_userinfo(row.url, secrets)
                server = await resolver.mcp(row)
                if server is not None:
                    resolved = server.resolved
                    secrets |= collect_secret_values(server.headers)
            else:
                resolved = await resolver.tool(row)
            if resolved is None:
                continue
            values = resolved.values.reveal()
            if values is None:
                raise ValueError("credential could not be opened")
            secrets |= collect_secret_values(values) | login_pair(values)
        except Exception as error:
            if runtime_access_enforced() and not _readers_own(row, resolved, context, identity):
                raise conversation_keys_unavailable() from error
            logger.debug("secret-collect skipped %s", row.id, exc_info=True)
    return secrets


def _readers_own(
    row: Tool | McpServer,
    resolved: ResolvedCredential | None,
    context: OrgContext,
    identity: AgentRunIdentity,
) -> bool:
    """Whether the key that could not be read can only be the reader's."""
    if resolved is not None:
        return resolved.credential_subject_id == context.user_id
    reader = (context.user_id, context.org_id, context.tenant_id)
    owned = [found for found in (None if row.is_system else row, row.credential) if found]
    return identity.credential_subject_user_id == context.user_id and all(
        (found.user_id, found.org_id, found.tenant_id) == reader for found in owned
    )


async def _model_secrets(
    db: AsyncSession, agent: Agent, context: OrgContext, identity: AgentRunIdentity
) -> set[str]:
    from app.agent_runtime.fallback_credentials import bind_fallback_credentials
    from app.llm_gateway.registry import registered_bindings
    from app.services.conversation_stream_service import resolve_fallback_chain

    secrets: set[str] = set()
    try:
        api_key = await resolve_llm_api_key_for_agent(
            db, agent, AgentCredentialAccess(context, identity), redaction=True
        )
        if api_key:
            secrets |= collect_secret_values(api_key)
    except LLMCredentialRequiredError:
        connected = agent.llm_credential
        if connected is not None and goes_to_another_provider(connected, agent.model):
            secrets |= collect_secret_values(
                await usable_chat_key(connected, agent.model, redaction=True)
            )
    except Exception:
        logger.debug("secret-collect api_key skipped for %s", agent.id, exc_info=True)

    model = getattr(agent, "model", None)
    if model is not None:
        collect_url_userinfo(getattr(model, "base_url", None), secrets)
        try:
            routes = await registered_bindings(
                db, model, agent, AgentCredentialAccess(context, identity), redaction=True
            )
            for binding in routes or []:
                secrets.update(collect_secret_values(binding.key))
        except Exception:
            logger.debug("secret-collect model routes skipped for %s", agent.id)

    try:
        fallback_chain = await resolve_fallback_chain(db, agent.model_fallback_list)
        fallback_chain = await bind_fallback_credentials(
            db, fallback_chain, agent, AgentCredentialAccess(context, identity), redaction=True
        )
        for entry in fallback_chain or []:
            if isinstance(entry, dict):
                collect_url_userinfo(entry.get("base_url"), secrets)
                secrets.update(collect_secret_values(entry.get("api_key")))
    except Exception:
        logger.debug("secret-collect fallback chain skipped for %s", agent.id, exc_info=True)

    return secrets


async def require_masked_read(db: AsyncSession, agent_id: uuid.UUID, context: OrgContext) -> None:
    """Refuse as :func:`collect_conversation_secret_values` refuses the conversation's
    readers (someone else's tool key that cannot be read; while nothing is enforced, any
    subagent, tool or key that is not the caller's), so a start whose answer could not be
    read is refused before anything is saved."""
    agent = await _load_masked_agent(db, agent_id, context)
    if agent is None:
        return
    identity = _chat_identity(agent, context)
    if await _masked_scope(agent, context, identity) is None or not runtime_access_enforced():
        return
    for node, account in _run_tree(agent, context, identity):
        await _tool_secrets(db, node, context, account)


async def _load_masked_agent(
    db: AsyncSession, agent_id: uuid.UUID, context: OrgContext
) -> Agent | None:
    with db.no_autoflush:
        result = await db.execute(
            org_scoped(select(Agent).where(Agent.id == agent_id), Agent, context)
            .options(*_agent_runtime_load_options())
            .execution_options(populate_existing=True, autoflush=False)
        )
        return result.unique().scalar_one_or_none()


def _chat_identity(agent: Agent, context: OrgContext) -> AgentRunIdentity:
    return resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name,
        identity_mode=agent.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=context.user_id,
    )


async def _masked_scope(
    agent: Agent, context: OrgContext, identity: AgentRunIdentity
) -> Literal["own", "shared"] | None:
    scope = await masking_scope(agent, context, identity)
    if scope == "own":
        require_legacy_runtime_tree(agent, context)
    return scope


def _redact_response_tool_calls(
    responses: list[MessageResponse],
    *,
    secret_values: Sequence[str] | None = None,
) -> None:
    """Redact every browser-facing message field after egress projection.

    The historical name is retained because ``chat_service`` exports this
    helper for compatibility.  GET/share paths call it after message-path
    projection, so content and tool arguments need the same explicit secret
    values outside a run-scoped ContextVar.
    """

    for response in responses:
        redacted_content = redact_protocol_data(
            "messages", response.content, secret_values=secret_values
        )
        if isinstance(redacted_content, str):
            response.content = redacted_content
        if response.tool_calls:
            redacted = redact_protocol_data(
                "messages", response.tool_calls, secret_values=secret_values
            )
            if isinstance(redacted, list) and all(isinstance(item, dict) for item in redacted):
                response.tool_calls = redacted
    from app.agent_runtime.message_utils import project_tool_sources

    project_tool_sources(responses)
