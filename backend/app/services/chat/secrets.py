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
    resolve_agent_run_identity,
)
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.run_secrets import collect_secret_values, collect_url_userinfo
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.run_agent_scope import masking_scope
from app.authz.runtime_capability_scope import require_runtime_capability_tree
from app.authz.scoping import org_scoped
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.schemas.conversation import MessageResponse
from app.services.chat.runtime_context import _agent_runtime_load_options, build_tools_config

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

    Deliberately does NOT use ``resolve_agent_context``: that additionally
    assembles every sub-agent config + resolves run identities, which is full
    run-prep cost on a polling endpoint (ADR-021 review #1). One ``select(Agent)``
    with the runtime eager-load chain + ``build_tools_config`` is the correct
    weight here. Best-effort: a missing agent / model / credential degrades to
    heuristics-only rather than failing the read.
    """

    from app.agent_runtime.fallback_credentials import bind_fallback_credentials
    from app.llm_gateway.registry import registered_bindings
    from app.services.conversation_stream_service import resolve_fallback_chain

    conversation = await require_private_conversation(db, conversation.id, context)
    secrets: set[str] = set()
    agent_id = getattr(conversation, "agent_id", None)
    if agent_id is None:
        return secrets
    try:
        agent = await _load_masked_agent(db, agent_id, context)
    except Exception:
        logger.debug("secret-collect agent load failed for %s", conversation.id, exc_info=True)
        return secrets
    if agent is None:
        return secrets
    identity = _chat_identity(agent, context)
    scope = await _masked_scope(agent, context, identity)
    if scope is None:
        return secrets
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
        logger.debug("secret-collect api_key skipped for %s", conversation.id, exc_info=True)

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
            logger.debug("secret-collect model routes skipped for %s", conversation.id)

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
        logger.debug("secret-collect fallback chain skipped for %s", conversation.id, exc_info=True)

    try:
        tools_config = await build_tools_config(
            agent,
            context=context,
            identity=identity,
            db=db,
            read_only=True,
            conversation_id=str(conversation.id),
        )
        for tool_config in tools_config or []:
            if not isinstance(tool_config, dict):
                continue
            secrets |= collect_secret_values(tool_config.get("credentials"))
            secrets |= collect_secret_values(tool_config.get("mcp_transport_headers"))
            collect_url_userinfo(tool_config.get("url"), secrets)
    except Exception:
        logger.debug("secret-collect tools_config skipped for %s", conversation.id, exc_info=True)

    return secrets


async def require_masked_read(db: AsyncSession, agent_id: uuid.UUID, context: OrgContext) -> None:
    """Refuse as :func:`collect_conversation_secret_values` refuses the conversation's
    readers (the caller's own agent with a subagent, tool or key that is not theirs), so a
    start whose answer could not be read is refused before anything is saved."""
    agent = await _load_masked_agent(db, agent_id, context)
    if agent is not None:
        await _masked_scope(agent, context, _chat_identity(agent, context))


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
        require_runtime_capability_tree(agent, context)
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
