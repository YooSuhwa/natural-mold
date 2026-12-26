"""Decide a run's model once, before it starts, and give every later start the same one."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.messages.utils import count_tokens_approximately
from pydantic import ValidationError
from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import company_tier, model_scope, stored_policy
from app.authz.conversation_run_scope import run_parent_conversation_scope
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.guardrails.policy import resolve
from app.guardrails.run import guard_for
from app.llm_gateway.capabilities import requires_vision, supports_request
from app.llm_gateway.contracts import CallSpec, Ledger
from app.llm_gateway.credentials import auxiliary_chat, gateway_enabled, model_route
from app.llm_gateway.routing import (
    Choice,
    RoutingPolicy,
    Signals,
    Tier,
    by_model,
    by_rule,
    stored_routing,
)
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.agent_workflow import AgentWorkflowLink
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_metrics import ConversationRunMetrics
from app.models.mcp_tool import AgentMcpToolLink
from app.models.message_attachment import MessageAttachment
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.tool import AgentToolLink
from app.services.conversation_run_queue_payload import input_preview
from app.services.system_credential_resolver import open_model_credential

logger = logging.getLogger(__name__)
TIERS: tuple[Tier, ...] = ("light", "standard", "strong")
Sessions = Callable[[], AbstractAsyncContextManager[AsyncSession]]
Classifier = Callable[[Sessions, RoutingPolicy, str, CallSpec], Awaitable[Choice]]
CLASSIFIER_TOKENS = 16


async def ask_classifier(
    sessions: Sessions,
    policy: RoutingPolicy,
    text: str,
    spec: CallSpec,
    *,
    ledger: Ledger | None = None,
) -> Choice:
    """Ask the company's small model. The call is recorded and billed like any other."""
    assert policy.classifier_model_id and spec.org_id and spec.agent_id  # noqa: S101
    async with sessions() as db:
        model = await usable_model(
            db, policy.classifier_model_id, tenant_id=spec.tenant_id, org_id=spec.org_id
        )
        agent = await db.get_one(Agent, spec.agent_id)
        if model is None:
            return Choice("standard", "classifier_unavailable")
        key, address, credential_id = await open_model_credential(
            db,
            credential_id=model.default_credential_id,
            model_base_url=model.base_url,
            provider=model.provider,
            tenant=await db.get_one(Tenant, spec.tenant_id),
        )
        guard = guard_for(
            await resolve(db, spec.tenant_id, agent.id, agent.runtime_profile), spec.tenant_id
        )
    if key is None:
        return Choice("standard", "classifier_unavailable")
    if guard is not None:
        [checked] = await guard.check([text], "llm_send")
        if checked.blocked:
            return Choice("standard", "classifier_blocked")
        text = checked.text
    route = model_route(model, key, credential_id=credential_id, base_url=model.base_url or address)
    async with auxiliary_chat(
        spec,
        route,
        enabled=gateway_enabled(spec.purpose),
        ledger=ledger,
        max_tokens=CLASSIFIER_TOKENS,
    ) as classifier:
        return await by_model(classifier, text)


async def usable_model(
    db: AsyncSession, model_id: UUID, *, tenant_id: UUID, org_id: UUID
) -> Model | None:
    """The model, when platform, company and organization all still offer it."""
    model = await db.scalar(
        select(Model).where(Model.id == model_id, model_scope(tenant_id), Model.kind == "chat")
    )
    tenant, org = await db.get(Tenant, tenant_id), await db.get(Organization, org_id)
    if (
        model is None
        or tenant is None
        or org is None
        or org.tenant_id != tenant_id
        or tenant.status != "active"
        or org.status != "active"
        or (model.retires_on is not None and model.retires_on <= datetime.now(UTC).date())
    ):
        return None
    company, source = company_tier(tenant), "company" if model.tenant_id else "platform"
    offered = (
        company.offers("model", model.id, source, available=model.is_visible)
        and company.reaches("model", model.id, source, org_id)
        and stored_policy(org.settings).enabled_for("model", model.id)
    )
    return model if offered else None


async def _signals(db: AsyncSession, queued: ConversationRunInput, agent: Agent) -> Signals:
    tool_sources = (
        AgentToolLink.agent_id,
        AgentMcpToolLink.agent_id,
        AgentWorkflowLink.agent_id,
        AgentSubAgentLink.parent_agent_id,
    )
    scope = (
        ConversationRun.conversation_id == queued.conversation_id,
        ConversationRun.id != queued.run_id,
        run_parent_conversation_scope(),
        Conversation.tenant_id == agent.tenant_id,
        Conversation.org_id == agent.org_id,
    )
    highest_tier = (
        select(
            func.max(
                case(
                    {tier: i for i, tier in enumerate(TIERS)},
                    value=ConversationRun.model_routing["tier"].as_string(),
                )
            )
        )
        .where(*scope, ConversationRun.model_routing.is_not(None))
        .scalar_subquery()
    )
    last_size = (
        select(
            ConversationRunMetrics.prompt_tokens
            + func.coalesce(ConversationRunMetrics.completion_tokens, 0)
        )
        .join(ConversationRun, ConversationRunMetrics.run_id == ConversationRun.id)
        .where(*scope, ConversationRunMetrics.prompt_tokens.is_not(None))
        .order_by(ConversationRun.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    values = (
        await db.execute(
            select(
                highest_tier,
                last_size,
                *(
                    select(func.count()).where(column == agent.id).scalar_subquery()
                    for column in tool_sources
                ),
            )
        )
    ).one()
    highest, prior, *tool_counts = values
    messages = (queued.input_payload or {}).get("messages")
    inputs = []
    if isinstance(messages, list):
        for item in messages:
            if isinstance(item, dict):
                content = item.get("content")
                if isinstance(content, str):
                    inputs.append(HumanMessage(content=content))
                elif isinstance(content, list):
                    parts: list[str | dict] = [
                        part for part in content if isinstance(part, str | dict)
                    ]
                    inputs.append(HumanMessage(content=parts))
    needs_vision = requires_vision(inputs)
    images = 0
    if queued.attachment_ids:
        images = (
            await db.scalar(
                select(func.count())
                .select_from(MessageAttachment)
                .where(
                    MessageAttachment.id.in_([UUID(str(key)) for key in queued.attachment_ids]),
                    private_scope_predicate(
                        MessageAttachment,
                        OrgContext(
                            tenant_id=agent.tenant_id, org_id=agent.org_id, user_id=queued.user_id
                        ),
                    ),
                    MessageAttachment.conversation_id == queued.conversation_id,
                    MessageAttachment.mime_type.like("image/%"),
                )
            )
            or 0
        )
    estimate = count_tokens_approximately(
        [SystemMessage(content=agent.system_prompt), *inputs],
        chars_per_token=2,
        tokens_per_image=1600,
    )
    if prior and inputs:
        latest = count_tokens_approximately([inputs[-1]], chars_per_token=2, tokens_per_image=1600)
        estimate = max(estimate, prior + latest)
    return Signals(
        input_preview(queued.input_payload) or "",
        len(queued.attachment_ids or ()),
        sum(tool_counts),
        TIERS[highest] if highest is not None else None,
        needs_vision=needs_vision or images > 0,
        input_tokens=estimate + images * 1600,
    )


async def decide_run_model(
    sessions: Sessions, input_id: UUID, *, classify: Classifier = ask_classifier
) -> None:
    """A run without a decision uses the agent's own model, so a failure here stops nothing."""
    try:
        await _decide(sessions, input_id, classify)
    except Exception as error:
        logger.warning(
            "model routing was skipped input_id=%s reason=%s", input_id, type(error).__name__
        )


async def _open_choice(
    db: AsyncSession, input_id: UUID
) -> tuple[ConversationRunInput, Agent, Tenant, Model | None] | None:
    """A question typed in a chat whose run has no decision yet, or ``None`` when none is due."""
    row = (
        await db.execute(
            select(ConversationRunInput, Agent, Tenant, Model)
            .join(ConversationRun, ConversationRun.id == ConversationRunInput.run_id)
            .join(Conversation, run_parent_conversation_scope())
            .join(Agent, Agent.id == ConversationRunInput.agent_id)
            .join(Tenant, Tenant.id == Conversation.tenant_id)
            .outerjoin(
                Model,
                (Model.id == Agent.model_id)
                & (Model.tenant_id.is_(None) | (Model.tenant_id == Conversation.tenant_id)),
            )
            .where(
                ConversationRunInput.id == input_id,
                ConversationRunInput.conversation_id == Conversation.id,
                Agent.id == Conversation.agent_id,
                Agent.tenant_id == Conversation.tenant_id,
                Agent.org_id == Conversation.org_id,
                ConversationRunInput.source == "chat",
                Conversation.source == "ui",
                ConversationRun.model_routing.is_(None),
            )
        )
    ).one_or_none()
    if row is None or row[1].org_id is None:
        return None
    due = stored_routing(row[2].settings).applies_to(row[1].org_id) or _successor(row[3])
    return (row[0], row[1], row[2], row[3]) if due else None


async def needs_choice(db: AsyncSession, input_id: UUID) -> bool:
    """A setting nobody can read leaves the agent's own model, like any other failure here."""
    try:
        return await _open_choice(db, input_id) is not None
    except ValidationError:
        logger.warning("the model routing setting is not valid input_id=%s", input_id)
        return False


async def _decide(sessions: Sessions, input_id: UUID, classify: Classifier) -> None:
    async with sessions() as db:
        found = await _open_choice(db, input_id)
        if found is None:
            return
        queued, agent, tenant, own = found
        policy = stored_routing(tenant.settings)
        run_id, tenant_id, org_id = queued.run_id, tenant.id, cast(UUID, agent.org_id)
        signals = await _signals(db, queued, agent)
        spec = CallSpec(
            "model_routing",
            tenant_id,
            org_id,
            queued.user_id,
            agent.id,
            origin_run_id=run_id,
            max_output_tokens=CLASSIFIER_TOKENS,
        )
        routes = policy.applies_to(org_id)
        choice = by_rule(signals, policy) if routes else Choice("standard", "routing_off")
        if choice is None and await _replacement(db, own, signals, tenant_id, org_id):
            choice = Choice("standard", "retired")
    if choice is None:
        choice = (
            await classify(sessions, policy, signals.text, spec)
            if policy.classifier_model_id
            else Choice("standard", "undecided")
        )
    async with sessions() as db:
        fresh = await _open_choice(db, input_id)
        if fresh is None:
            return
        current, current_agent, tenant, own = fresh
        if (
            current.run_id != run_id
            or current_agent.id != agent.id
            or current_agent.model_id != agent.model_id
            or current_agent.org_id != org_id
            or tenant.id != tenant_id
            or stored_routing(tenant.settings) != policy
        ):
            return
        replacement = await _replacement(db, own, signals, tenant_id, org_id)
        target = policy.model_for(choice.tier) if not replacement else None
        model = replacement or (
            target and await usable_model(db, target, tenant_id=tenant_id, org_id=org_id)
        )
        reason = "retired" if replacement else choice.reason
        if target and (not model or not _fits(own, model, signals)):
            model, reason = None, f"{reason}:model_unavailable"
        applied = replacement is not None or (policy.mode == "on" and model is not None)
        if _successor(own) and not applied:
            model, reason = None, "retired:model_unavailable"
        note: dict[str, Any] = {
            "tier": choice.tier if model and model.id == target else "standard",
            "reason": reason,
            "model_id": str(model.id) if model else None,
            "policy_version": policy.version,
            "mode": policy.mode,
            "agent_model_id": str(own.id) if own else None,
            "price_delta": _price_delta(own, model),
            "applied": applied,
        }
        await db.execute(
            update(ConversationRun)
            .where(ConversationRun.id == run_id, ConversationRun.model_routing.is_(None))
            .values(
                model_routing=note,
                routed_model_id=model.id if applied and model else None,
                updated_at=ConversationRun.updated_at,
            )
            .execution_options(synchronize_session=False)
        )
        await db.commit()


def _successor(own: Model | None) -> UUID | None:
    """The model an administrator named for the time after the provider stops this one."""
    ended = own and own.retires_on and own.retires_on <= datetime.now(UTC).date()
    return own.successor_model_id if own and ended else None


async def _replacement(
    db: AsyncSession, own: Model | None, signals: Signals, tenant_id: UUID, org_id: UUID
) -> Model | None:
    successor = _successor(own)
    if successor is None:
        return None
    model = await usable_model(db, successor, tenant_id=tenant_id, org_id=org_id)
    return model if model and _fits(own, model, signals) else None


def _fits(own: Model | None, model: Model, signals: Signals) -> bool:
    return own is not None and supports_request(
        supports_vision=model.supports_vision,
        supports_function_calling=model.supports_function_calling,
        context_window=model.context_window,
        needs_vision=signals.needs_vision,
        needs_tools=signals.tools > 0,
        input_tokens=signals.input_tokens,
    )


def _price_delta(own: Model | None, candidate: Model | None) -> dict[str, str] | None:
    if not own or not candidate:
        return None
    original, target = own.cost_per_input_token, candidate.cost_per_input_token
    output, new_output = own.cost_per_output_token, candidate.cost_per_output_token
    if original is None or target is None or output is None or new_output is None:
        return None

    def rates(model: Model, plain: Decimal) -> tuple[Decimal, Decimal]:
        read, write = model.cost_per_cache_read_token, model.cost_per_cache_write_token
        return (
            plain if read is None else read,
            plain if write is None else write,
        )

    own_read, own_write = rates(own, original)
    candidate_read, candidate_write = rates(candidate, target)
    return {
        "input": str(original - target),
        "output": str(output - new_output),
        "read": str(own_read - candidate_read),
        "write": str(own_write - candidate_write),
    }


async def routed_model_id(db: AsyncSession, run_id: UUID) -> UUID | None:
    """A run that goes on after a pause keeps the model of the run it belongs to."""
    seen: set[UUID] = set()
    current: UUID | None = run_id
    while current is not None and current not in seen:
        seen.add(current)
        row = (
            await db.execute(
                select(
                    ConversationRun.routed_model_id,
                    ConversationRun.source,
                    ConversationRun.parent_run_id,
                ).where(ConversationRun.id == current)
            )
        ).one_or_none()
        if row is None or row.routed_model_id is not None or row.source != "resume":
            return row.routed_model_id if row else None
        current = row.parent_run_id
    return None
