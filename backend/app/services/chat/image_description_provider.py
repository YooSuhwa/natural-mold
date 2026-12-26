"""Resolve one organization-approved destination for the run's own attachment."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.attachment_scope import private_attachment_predicate
from app.authz.company_catalog import company_tier, stored_policy
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.private_actor import require_private_actor
from app.authz.run_agent_loader import require_shared_run_agent, run_agent_scope_predicate
from app.authz.run_decisions import fresh_run_decision_scope, require_decided
from app.authz.runtime import runtime_authz
from app.authz.scoping import private_scope_predicate
from app.authz.service_types import Verdict
from app.credentials.boundary import open_values
from app.credentials.company_use import company_credential_usable
from app.exceptions import AppError
from app.llm_gateway.key_reference import key_stays_with_authz
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.message_attachment import MessageAttachment
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.outbound.hosts import host_allowed, host_of
from app.schemas.org_image_description import ImageDescriptionPolicy, https_base_url
from app.services.chat.image_description_wire import (
    ImageDescriptionWireError,
    send_image_description,
)
from app.tenancy.attribution import attribute_run

CredentialScope = Literal["personal", "tenant"]
ImageDescriptionReason = Literal[
    "policy_disabled",
    "access_denied",
    "model_unavailable",
    "size_limit",
    "budget_limit",
    "provider_timeout",
    "provider_failed",
]
_CANONICAL_BASES = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
_IMAGE_TYPES = frozenset({"image/png", "image/webp", "image/jpeg", "image/gif"})


class ImageDescriptionDenied(Exception):
    def __init__(self, code: ImageDescriptionReason) -> None:
        self.code: ImageDescriptionReason = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class ImageDescriptionTarget:
    attachment: MessageAttachment = field(repr=False)
    model_id: UUID
    policy_fingerprint: str
    max_input_bytes: int
    context_window: int
    model_name: str
    policy: ImageDescriptionPolicy
    credential_scope: CredentialScope
    input_rate: Decimal
    output_rate: Decimal
    api_key: str | None = field(repr=False)
    run_id: UUID | None
    agent_id: UUID | None
    credential_id: UUID


@dataclass(frozen=True, slots=True)
class ImageDescriptionResult:
    description: str = field(repr=False)
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal
    credential_scope: CredentialScope
    gateway_booked: bool


async def _require_use(context: OrgContext, resource: str) -> None:
    await require_decided(
        runtime_authz(),
        Principal.for_user(context),
        "can_use",
        resource,
        min_visible="can_use",
        resource_org_id=context.org_id,
        legacy=Verdict.ALLOW,
        not_found=authorization_error("not_found"),
    )


async def _check_credential(
    db: AsyncSession, credential: Credential, context: OrgContext
) -> CredentialScope:
    if credential.status != "active":
        raise ImageDescriptionDenied("access_denied")
    if credential.scope == "tenant":
        if not await company_credential_usable(
            db,
            credential,
            user_id=context.user_id,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
        ):
            raise ImageDescriptionDenied("access_denied")
        return "tenant"
    if (
        credential.scope != "personal"
        or credential.is_system
        or credential.user_id != context.user_id
        or credential.org_id != context.org_id
        or credential.tenant_id != context.tenant_id
    ):
        raise ImageDescriptionDenied("access_denied")
    await _require_use(context, f"credential:{credential.id}")
    return "personal"


def _validate_model(
    model: Model, policy: ImageDescriptionPolicy, org: Organization, tenant: Tenant
) -> tuple[Decimal, Decimal]:
    if (
        model.tenant_id not in (None, tenant.id)
        or model.kind != "chat"
        or model.supports_vision is not True
        or model.provider != policy.provider
    ):
        raise ImageDescriptionDenied("model_unavailable")
    company = company_tier(tenant)
    source = "company" if model.tenant_id else "platform"
    if not (
        company.offers("model", model.id, source, available=model.is_visible)
        and company.reaches("model", model.id, source, org.id)
        and stored_policy(org.settings).enabled_for("model", model.id)
    ):
        raise ImageDescriptionDenied("access_denied")
    base = model.base_url or _CANONICAL_BASES.get(policy.provider)
    if not base or https_base_url(base) != policy.base_url:
        raise ImageDescriptionDenied("model_unavailable")
    if policy.provider == "openai" and policy.base_url != _CANONICAL_BASES["openai"]:
        raise ImageDescriptionDenied("model_unavailable")
    rate_in, rate_out = model.cost_per_input_token, model.cost_per_output_token
    if (
        rate_in is None
        or rate_out is None
        or rate_in < 0
        or rate_out < 0
        or not model.context_window
        or model.context_window < 1
    ):
        raise ImageDescriptionDenied("budget_limit")
    cap = rate_in * model.context_window + rate_out * policy.max_output_tokens
    if cap > policy.max_cost_usd:
        raise ImageDescriptionDenied("budget_limit")
    return rate_in, rate_out


async def _dispatch_key(credential: Credential, policy: ImageDescriptionPolicy) -> str:
    try:
        if key_stays_with_authz(credential, policy.provider, policy.base_url):
            return ""
        values = await open_values(credential, "run")
    except Exception:
        raise ImageDescriptionDenied("model_unavailable") from None
    key = values.get("api_key")
    base = values.get("base_url") or _CANONICAL_BASES.get(policy.provider)
    if not isinstance(key, str) or not key or not isinstance(base, str):
        raise ImageDescriptionDenied("model_unavailable")
    if https_base_url(base) != policy.base_url:
        raise ImageDescriptionDenied("access_denied")
    return key


async def resolve_image_description_target(
    db: AsyncSession,
    *,
    context: OrgContext,
    run_id: UUID,
    conversation_id: UUID,
    attachment_id: UUID,
    require_running: bool = False,
) -> ImageDescriptionTarget:
    """Recheck current authority. Read/accept can pin a target but never open a key."""
    return await _authorized_target(
        db, context, run_id, conversation_id, attachment_id, require_running
    )


async def resolve_queued_image_description_target(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_id: UUID,
    attachment_id: UUID,
) -> ImageDescriptionTarget:
    """Pin the input before a queued run exists, using normal chat identity attribution."""
    return await _authorized_target(db, context, None, conversation_id, attachment_id, False)


async def _authorized_target(
    db: AsyncSession,
    context: OrgContext,
    run_id: UUID | None,
    conversation_id: UUID,
    attachment_id: UUID,
    require_running: bool,
) -> ImageDescriptionTarget:
    try:
        with fresh_run_decision_scope():
            return await _resolve_target(
                db, context, run_id, conversation_id, attachment_id, require_running
            )
    except AppError:
        raise ImageDescriptionDenied("access_denied") from None
    except (ValidationError, ValueError):
        raise ImageDescriptionDenied("model_unavailable") from None


async def _credential_subject(
    db: AsyncSession,
    context: OrgContext,
    run_id: UUID | None,
    conversation_id: UUID,
    require_running: bool,
) -> tuple[UUID, UUID | None]:
    if run_id is None:
        agent = await db.scalar(
            select(Agent)
            .join(Conversation, Conversation.agent_id == Agent.id)
            .where(
                Conversation.id == conversation_id,
                private_scope_predicate(Conversation, context),
                run_agent_scope_predicate(context),
                Agent.archived_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        if agent is None:
            raise ImageDescriptionDenied("access_denied")
        await require_shared_run_agent(agent, context)
        return attribute_run("chat", context, agent).credential_subject_user_id, agent.id
    run = await db.scalar(
        select(ConversationRun)
        .where(
            ConversationRun.id == run_id,
            ConversationRun.conversation_id == conversation_id,
            ConversationRun.tenant_id == context.tenant_id,
            ConversationRun.org_id == context.org_id,
            private_run_predicate(context),
        )
        .execution_options(populate_existing=True)
    )
    if not run or run.run_source != "CHAT" or run.credential_subject_user_id is None:
        raise ImageDescriptionDenied("access_denied")
    if require_running and (
        run.status != "running" or not run.is_active or run.cancel_requested_at
    ):
        raise ImageDescriptionDenied("access_denied")
    return run.credential_subject_user_id, run.agent_id


async def _resolve_target(
    db: AsyncSession,
    context: OrgContext,
    run_id: UUID | None,
    conversation_id: UUID,
    attachment_id: UUID,
    require_running: bool,
) -> ImageDescriptionTarget:
    org, tenant, policy = await load_image_description_policy(db, context)
    subject_id, agent_id = await _credential_subject(
        db, context, run_id, conversation_id, require_running
    )
    attachment = await db.scalar(
        select(MessageAttachment)
        .where(
            MessageAttachment.id == attachment_id,
            MessageAttachment.conversation_id == conversation_id,
            private_attachment_predicate(context),
        )
        .execution_options(populate_existing=True)
    )
    if attachment is None:
        raise ImageDescriptionDenied("access_denied")
    validate_image_description_attachment(attachment, policy.max_input_bytes)
    route = await load_image_description_route(db, org, tenant, policy)
    grant = await route.authorize(db, context, subject_id)
    key = await _dispatch_key(route.credential, policy) if require_running else None
    return ImageDescriptionTarget(
        attachment,
        route.model.id,
        grant.policy_fingerprint,
        policy.max_input_bytes,
        int(route.model.context_window or 0),
        route.model.model_name,
        policy,
        grant.credential_scope,
        route.input_rate,
        route.output_rate,
        key,
        run_id,
        agent_id,
        route.credential.id,
    )


def validate_image_description_attachment(
    attachment: MessageAttachment, max_input_bytes: int
) -> None:
    if attachment.mime_type.lower() not in _IMAGE_TYPES:
        raise ImageDescriptionDenied("access_denied")
    if not 0 < attachment.size_bytes <= max_input_bytes:
        raise ImageDescriptionDenied("size_limit")


async def load_image_description_policy(
    db: AsyncSession,
    context: OrgContext,
) -> tuple[Organization, Tenant, ImageDescriptionPolicy]:
    await require_private_actor(db, context)
    org = await db.get(Organization, context.org_id, populate_existing=True)
    tenant = await db.get(Tenant, context.tenant_id, populate_existing=True)
    if not org or not tenant or org.tenant_id != tenant.id:
        raise ImageDescriptionDenied("access_denied")
    configured = (org.settings or {}).get("image_description")
    if configured is None:
        raise ImageDescriptionDenied("policy_disabled")
    return org, tenant, ImageDescriptionPolicy.model_validate(configured)


@dataclass(frozen=True, slots=True)
class ImageDescriptionReadGrant:
    model_id: UUID
    max_input_bytes: int
    policy_fingerprint: str
    credential_scope: CredentialScope


@dataclass(frozen=True, slots=True)
class ImageDescriptionRoute:
    model: Model
    credential: Credential = field(repr=False)
    input_rate: Decimal
    output_rate: Decimal
    policy: ImageDescriptionPolicy
    epoch: int

    async def authorize(
        self,
        db: AsyncSession,
        context: OrgContext,
        subject_id: UUID,
    ) -> ImageDescriptionReadGrant:
        subject = replace(context, user_id=subject_id)
        if subject.user_id != context.user_id:
            await require_private_actor(db, subject)
        await _require_use(subject, f"llm_model:{self.model.id}")
        scope = await _check_credential(db, self.credential, subject)
        binding = {
            "policy": self.policy.model_dump(mode="json"),
            "authority_version": self.epoch,
            "name": self.model.model_name,
            "input_rate": str(self.input_rate),
            "output_rate": str(self.output_rate),
            "context_window": self.model.context_window,
            "credential_id": str(self.credential.id),
            "credential_version": self.credential.updated_at.isoformat(),
            "subject": str(subject.user_id),
        }
        fingerprint = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
        return ImageDescriptionReadGrant(
            self.model.id, self.policy.max_input_bytes, fingerprint, scope
        )


async def load_image_description_route(
    db: AsyncSession,
    org: Organization,
    tenant: Tenant,
    policy: ImageDescriptionPolicy,
) -> ImageDescriptionRoute:
    model = await db.get(Model, policy.model_id, populate_existing=True)
    if not model or model.default_credential_id is None:
        raise ImageDescriptionDenied("model_unavailable")
    rate_in, rate_out = _validate_model(model, policy, org, tenant)
    credential = await db.get(Credential, model.default_credential_id, populate_existing=True)
    if not credential or credential.definition_key != policy.provider:
        raise ImageDescriptionDenied("model_unavailable")
    if credential.allowed_hosts and not host_allowed(
        host_of(policy.base_url), credential.allowed_hosts
    ):
        raise ImageDescriptionDenied("access_denied")
    return ImageDescriptionRoute(model, credential, rate_in, rate_out, policy, org.authz_epoch)


async def describe_image(
    target: ImageDescriptionTarget,
    *,
    image: bytes,
    mime_type: str,
    question: str,
    receipt_id: UUID | None = None,
) -> ImageDescriptionResult:
    """Send a validated raster and this turn's question once; no chat history or file names."""
    from app.llm_gateway.adapters import metered_guard, send_once
    from app.llm_gateway.contracts import BudgetExceeded, CallSpec, Route, Usage
    from app.llm_gateway.credentials import gateway_enabled

    if target.api_key is None or mime_type not in _IMAGE_TYPES:
        raise ImageDescriptionDenied("access_denied")
    if not (0 < len(image) <= target.max_input_bytes) or (
        not question.strip() or len(question) > 2000
    ):
        raise ImageDescriptionDenied("size_limit")
    spec = CallSpec(
        "image_description",
        target.attachment.tenant_id,
        target.attachment.org_id,
        target.attachment.user_id,
        target.agent_id,
        target.run_id,
        max_output_tokens=target.policy.max_output_tokens,
    )
    route = Route(
        target.policy.provider,
        target.model_name,
        target.api_key,
        base_url=target.policy.base_url,
        model_id=target.model_id,
        credential_id=target.credential_id,
        input_price=target.input_rate,
        output_price=target.output_rate,
    )
    guard = metered_guard(spec, route) if gateway_enabled(spec.purpose) else None
    active = guard.route if guard else route

    async def attempt() -> tuple[str, int, int]:
        result = await send_image_description(
            endpoint=target.policy.base_url + "/chat/completions",
            api_key=active.api_key,
            model_name=target.model_name,
            image=image,
            mime_type=mime_type,
            question=question,
            max_output_tokens=target.policy.max_output_tokens,
            timeout_seconds=target.policy.timeout_seconds,
            via_gateway=active.transport == "agentgateway",
        )
        if result[1] > target.context_window:
            raise ImageDescriptionWireError("provider_failed")
        return result

    try:
        if guard is None:
            description, incoming, outgoing = await attempt()
        else:
            description, incoming, outgoing = await send_once(
                guard,
                attempt,
                measure=lambda reply: Usage(reply[1], reply[2]),
                input_tokens=target.context_window,
                event_id=receipt_id,
            )
    except ImageDescriptionWireError as exc:
        raise ImageDescriptionDenied(exc.code) from None
    except BudgetExceeded:
        raise ImageDescriptionDenied("budget_limit") from None
    except Exception:
        raise ImageDescriptionDenied("provider_failed") from None
    return ImageDescriptionResult(
        description,
        incoming,
        outgoing,
        incoming * target.input_rate + outgoing * target.output_rate,
        target.credential_scope,
        guard is not None,
    )
