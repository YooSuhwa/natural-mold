"""Decide a run's model once, before it starts, and give every later start the same one."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import company_tier, model_scope, stored_policy
from app.guardrails.policy import resolve
from app.guardrails.run import guard_for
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
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.mcp_tool import AgentMcpToolLink
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.tool import AgentToolLink
from app.services.conversation_run_queue_payload import input_preview
from app.services.system_credential_resolver import open_model_credential

logger = logging.getLogger(__name__)
ORDER: dict[str, int] = {"light": 0, "standard": 1, "strong": 2}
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
    if not key:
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
    if model is None or tenant is None or org is None:
        return None
    company, source = company_tier(tenant), "company" if model.tenant_id else "platform"
    offered = (
        company.offers("model", model.id, source, available=model.is_visible)
        and company.reaches("model", model.id, source, org_id)
        and stored_policy(org.settings).enabled_for("model", model.id)
    )
    return model if offered else None


async def _signals(db: AsyncSession, queued: ConversationRunInput) -> Signals:
    tools = 0
    for link in (AgentToolLink, AgentMcpToolLink):
        tools += (
            await db.scalar(
                select(func.count()).select_from(link).where(link.agent_id == queued.agent_id)
            )
            or 0
        )
    earlier = await db.scalars(
        select(ConversationRun.model_routing).where(
            ConversationRun.conversation_id == queued.conversation_id,
            ConversationRun.model_routing.is_not(None),
        )
    )
    tiers = [str(row["tier"]) for row in earlier if row]
    return Signals(
        input_preview(queued.input_payload) or "",
        len(queued.attachment_ids or ()),
        tools,
        cast(Tier, max(tiers, key=lambda tier: ORDER[tier])) if tiers else None,
    )


async def decide_run_model(
    sessions: Sessions, input_id: UUID, *, classify: Classifier = ask_classifier
) -> None:
    """A run without a decision uses the agent's own model, so a failure here stops nothing."""
    try:
        await _decide(sessions, input_id, classify)
    except Exception:
        logger.warning("model routing was skipped input_id=%s", input_id, exc_info=True)


async def _open_choice(
    db: AsyncSession, input_id: UUID
) -> tuple[ConversationRunInput, Agent, Tenant, Model | None] | None:
    """A question typed in a chat whose run has no decision yet, or ``None`` when none is due."""
    row = (
        await db.execute(
            select(ConversationRunInput, Agent, Tenant, Model)
            .join(ConversationRun, ConversationRun.id == ConversationRunInput.run_id)
            .join(Conversation, Conversation.id == ConversationRunInput.conversation_id)
            .join(Agent, Agent.id == ConversationRunInput.agent_id)
            .join(Tenant, Tenant.id == Conversation.tenant_id)
            .outerjoin(Model, Model.id == Agent.model_id)
            .where(
                ConversationRunInput.id == input_id,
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
        policy, successor = stored_routing(tenant.settings), _successor(own)
        run_id, tenant_id, org_id = queued.run_id, tenant.id, cast(UUID, agent.org_id)
        signals = await _signals(db, queued)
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
    if choice is None:
        choice = (
            await classify(sessions, policy, signals.text, spec)
            if policy.classifier_model_id
            else Choice("standard", "undecided")
        )
    async with sessions() as db:
        target = policy.model_for(choice.tier)
        model = target and await usable_model(db, target, tenant_id=tenant_id, org_id=org_id)
        reason = choice.reason
        if target and (not model or not _fits(own, model, signals)):
            model, reason = None, f"{reason}:model_unavailable"
        applied = policy.mode == "on" and model is not None
        if successor and not applied:
            model = await usable_model(db, successor, tenant_id=tenant_id, org_id=org_id)
            applied = model is not None and _fits(own, model, signals)
            model = model if applied else None
            reason = "retired" if applied else "retired:model_unavailable"
        note: dict[str, Any] = {
            "tier": choice.tier if model and model.id == target else "standard",
            "reason": reason,
            "model_id": str(model.id) if model else None,
            "policy_version": policy.version,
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


def _fits(own: Model | None, model: Model, signals: Signals) -> bool:
    if own is None or (signals.tools and model.supports_function_calling is False):
        return False
    return not own.context_window or (model.context_window or 0) >= min(own.context_window, 128_000)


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
