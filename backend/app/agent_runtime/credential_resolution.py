"""Agent → LLM API key resolution.

Single source of truth for "which API key should this agent's runtime use".
Mirrors :func:`app.services.credential_resolver.resolve_credential_for_model`
but operates on an :class:`Agent` (with eager-loaded ``llm_credential`` and
``model``) and binds a credential ID for agentgateway or opens a key for direct sends.

Tiered policy:
  1. ``agent.llm_credential`` (the agent's explicit binding).
  2. ``agent.model.default_credential_id`` (captured at Add-model time —
     respects user intent without forcing every agent to re-bind).
  3. Provider-matched user-owned credential.
  4. Provider-matched company shared credential designated to the run's organization.

Tier 2 also takes a company shared credential set as the model default when the company
designated it to the run's organization (``app.credentials.company_use``). Platform
credentials never serve agent chat. Missing credentials raise
``LLMCredentialRequiredError``. Builder,
Assistant, and other service flows use ``system_credential_resolver`` instead.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.authz.run_decisions import require_decided
from app.authz.runtime import runtime_authz
from app.authz.scoping import private_scoped
from app.authz.service import AuthzService
from app.authz.service_types import Verdict
from app.config import settings
from app.credentials import service as credential_service
from app.credentials.boundary import current_first, has_expired, open_values, require_current
from app.credentials.company_use import company_credential_usable, company_credentials_for
from app.credentials.run_subject import subject_for_agent
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.exceptions import AppError
from app.llm_gateway.key_reference import key_stays_with_authz
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.model import Model

logger = logging.getLogger(__name__)


LlmCredentialScope = Literal["personal", "tenant"]
_resolved_credential: ContextVar[tuple[LlmCredentialScope, str, str] | None] = ContextVar(
    "resolved_llm_credential", default=None
)


def resolved_llm_credential_scope() -> LlmCredentialScope | None:
    """Whose key the last ``resolve_llm_api_key_for_agent`` call in this task returned:
    ``personal`` (a user's own), ``tenant`` (a company shared key) or ``None`` (no key).

    Read right after the call; run configs copy it so token usage can tell company-key
    spend apart (plan P2 Q2).
    """
    resolved = _resolved_credential.get()
    return resolved[0] if resolved else None


def resolved_llm_credential_id() -> str | None:
    """The credential used, including model defaults and automatic provider matches."""
    resolved = _resolved_credential.get()
    return resolved[1] if resolved else None


def resolved_llm_credential_version() -> str | None:
    """Revision of the credential whose bytes the runtime has already bound."""
    resolved = _resolved_credential.get()
    return resolved[2] if resolved else None


def _used(cred: Credential) -> None:
    _resolved_credential.set(
        (
            "tenant" if cred.scope == "tenant" else "personal",
            str(cred.id),
            cred.updated_at.isoformat(),
        )
    )


class LLMCredentialRequiredError(AppError):
    """Raised when an agent chat reaches LLM call with no usable key.

    User-facing agent chats — for *every* user, including super_users —
    must run on a credential the run's subject registered, or on a company
    shared credential designated to the run's organization (ADR-016 §9).
    System credentials are reserved for operator-managed service flows
    (Fix Agent / builder / image generation) routed through a separate
    resolver. Returning ``None`` here would silently fall back to the
    operator's key for super_users too, billing them personally. See
    ADR-016 §4.2.
    """

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            code="llm_credential_required",
            message=message
            or (
                "본인의 LLM API 키가 등록되어 있지 않습니다. "
                "/credentials 페이지에서 키를 등록한 뒤 다시 시도해주세요."
            ),
            status=422,
        )


async def resolve_llm_api_key_for_agent(
    db: AsyncSession,
    agent: Agent,
    access: AgentCredentialAccess,
    *,
    redaction: bool = False,
) -> str | None:
    """Bind an authorized key to the agent or open it for a masked read.

    Raises ``LLMCredentialRequiredError`` when no usable user-owned credential
    exists.

    INFO 레벨 trace 를 한 줄씩 emit — 어느 단계에서 키가 결정/실패했는지
    backend stdout 로 진단 가능 (silent fail 회귀 방지).
    """

    _resolved_credential.set(None)
    subject = access.subject_context
    subject_user_id = subject.user_id
    model = getattr(agent, "model", None)
    if _allows_keyless_dev_model(model):
        logger.info(
            "agent %s: keyless dev model provider=%s",
            agent.id,
            getattr(model, "provider", None),
        )
        return None

    moderation = needs_moderation_key(agent)
    if await connected_key_misplaced(agent, access):
        logger.warning("agent %s: llm_credential is for another provider", agent.id)
        raise LLMCredentialRequiredError(
            f"에이전트 '{agent.name}'에 연결한 키가 지금 모델과 다른 제공자의 키입니다. "
            "그 에이전트의 설정에서 모델에 맞는 키를 다시 골라 주세요."
        )
    cred = getattr(agent, "llm_credential", None)
    if cred is not None and access.permits_connection(cred.id):
        if _credential_owned_by_subject(cred, subject) or await llm_credential_delegated(
            cred, agent, access
        ):
            key = await usable_chat_key(cred, model, direct=moderation, redaction=redaction)
            if key is not None:
                _used(cred)
                logger.info(
                    "agent %s: api_key from agent.llm_credential for subject %s",
                    agent.id,
                    subject_user_id,
                )
                return key
        else:
            logger.warning(
                "agent %s: llm_credential_id=%s not owned by credential subject %s",
                agent.id,
                cred.id,
                subject_user_id,
            )
            cred = None
    if cred is not None:
        logger.warning(
            "agent %s: llm_credential decrypt returned None, trying model.default",
            agent.id,
        )

    if (
        model is not None
        and model.default_credential_id is not None
        and access.permits_connection(model.default_credential_id)
    ):
        fallback_cred = await credential_service.get_for_user(
            db, model.default_credential_id, subject
        )
        if fallback_cred is None:
            company_default = await db.get(Credential, model.default_credential_id)
            if company_default is not None and await _company_usable(
                db, company_default, agent, access
            ):
                fallback_cred = company_default
        if fallback_cred is not None:
            key = await usable_chat_key(
                fallback_cred, model, direct=moderation, redaction=redaction
            )
            if key is not None:
                _used(fallback_cred)
                logger.info(
                    "agent %s: api_key from model.default_credential (id=%s)",
                    agent.id,
                    fallback_cred.id,
                )
                return key
            logger.warning(
                "agent %s: model.default_credential decrypt returned None",
                agent.id,
            )
        else:
            logger.warning(
                "agent %s: model.default_credential_id=%s not owned by user %s",
                agent.id,
                model.default_credential_id,
                subject_user_id,
            )

    expired: Credential | None = None
    if model is not None and model.provider in PROVIDER_TO_DEFINITION_KEY:
        definition_key = PROVIDER_TO_DEFINITION_KEY[model.provider]
        allowed = access.allowed_connections
        candidates = (
            await db.execute(
                private_scoped(select(Credential), Credential, subject)
                .where(
                    Credential.is_system.is_(False),
                    Credential.definition_key == definition_key,
                    Credential.status == "active",
                    *((Credential.id.in_(allowed),) if allowed is not None else ()),
                )
                .order_by(*current_first())
                .limit(None if definition_key == "openai_compatible" else 1)
            )
        ).scalars()
        for matches in candidates:
            if has_expired(matches) and not redaction:
                expired = matches
                break
            key = await usable_chat_key(
                matches, model, automatic=True, direct=moderation, redaction=redaction
            )
            if key is not None:
                _used(matches)
                logger.info(
                    "agent %s: api_key from provider-matched user credential"
                    " (id=%s, definition=%s)",
                    agent.id,
                    matches.id,
                    definition_key,
                )
                return key

    if model is not None and model.provider in PROVIDER_TO_DEFINITION_KEY:
        definition_key = PROVIDER_TO_DEFINITION_KEY[model.provider]
        companies = await company_credentials_for(db, subject.tenant_id, definition_key)
        for company_cred in sorted(companies, key=has_expired):
            if not access.permits_connection(company_cred.id) or not await _company_usable(
                db, company_cred, agent, access
            ):
                continue
            if has_expired(company_cred) and not redaction:
                expired = company_cred
                break
            key = await usable_chat_key(company_cred, model, direct=moderation, redaction=redaction)
            if key is not None:
                _used(company_cred)
                logger.info(
                    "agent %s: api_key from company credential (id=%s, definition=%s)",
                    agent.id,
                    company_cred.id,
                    definition_key,
                )
                return key

    if expired is not None:
        require_current(expired)
    logger.info(
        "agent %s: no user-owned LLM credential for owner %s — raising",
        agent.id,
        subject_user_id,
    )
    raise LLMCredentialRequiredError()


def _allows_keyless_dev_model(model: object | None) -> bool:
    return (
        model is not None
        and getattr(model, "provider", None) == "e2e_scripted"
        and settings.e2e_scripted_model_enabled
        and settings.app_env.lower() != "production"
    )


def _credential_owned_by_subject(cred: Credential, subject: OrgContext) -> bool:
    return (
        cred.user_id == subject.user_id
        and cred.org_id == subject.org_id
        and cred.tenant_id == subject.tenant_id
        and bool(getattr(cred, "is_system", False)) is False
        and getattr(cred, "status", "active") == "active"
    )


async def llm_credential_delegated(
    cred: Credential,
    agent: Agent,
    access: AgentCredentialAccess,
    *,
    authz: AuthzService | None = None,
) -> bool:
    """Tier 1 delegation (11.3): a credential the run does not own is usable when the
    11.1 decision subject (``agent:A`` for fixed runs, ``user:caller`` for caller-identity
    runs) has ``credential#can_use``. Legacy keeps the owner-only answer."""
    context = access.context
    if (
        bool(getattr(cred, "is_system", False))
        or (cred.org_id, cred.tenant_id) != (context.org_id, context.tenant_id)
        or getattr(cred, "status", "active") != "active"
    ):
        return False
    subject = subject_for_agent(agent, context, access.identity)
    try:
        await require_decided(
            authz or runtime_authz(),
            subject.principal,
            "can_use",
            f"credential:{cred.id}",
            min_visible="can_use",
            resource_org_id=cred.org_id,
            legacy=Verdict.NOT_FOUND,
            not_found=authorization_error("not_found"),
        )
    except AppError as denied:
        if denied.status in (403, 404):
            return False
        raise
    return True


async def _company_usable(
    db: AsyncSession,
    cred: Credential,
    agent: Agent,
    access: AgentCredentialAccess,
    *,
    authz: AuthzService | None = None,
) -> bool:
    context = access.context
    return await company_credential_usable(
        db,
        cred,
        user_id=access.identity.credential_subject_user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        run_source=subject_for_agent(agent, context, access.identity).principal.run_source,
        authz=authz,
    )


def key_fits_model(cred: Credential, model: Model | None) -> bool:
    """The key the agent is connected to belongs to the model's provider."""
    return model is None or cred.definition_key == PROVIDER_TO_DEFINITION_KEY.get(model.provider)


def goes_to_another_provider(cred: Credential, model: Model | None) -> bool:
    """A run stops here rather than send the key there or quietly use another one. An
    ``openai_compatible`` key is only ever sent to its own address, so it is passed over."""
    return cred.definition_key != "openai_compatible" and not key_fits_model(cred, model)


async def connected_key_misplaced(
    agent: Agent, access: AgentCredentialAccess, *, authz: AuthzService | None = None
) -> bool:
    """Whether a run by this subject reaches the connected key and stops because of it. A
    caller who may not use the owner's key runs on their own instead."""
    cred, model = getattr(agent, "llm_credential", None), getattr(agent, "model", None)
    if (
        cred is None
        or _allows_keyless_dev_model(model)
        or not goes_to_another_provider(cred, model)
    ):
        return False
    return access.permits_connection(cred.id) and (
        _credential_owned_by_subject(cred, access.subject_context)
        or await llm_credential_delegated(cred, agent, access, authz=authz)
    )


def needs_moderation_key(agent: Agent) -> bool:
    return any(
        item.get("type") == "openai_moderation" and item.get("enabled", True)
        for item in getattr(agent, "middleware_configs", None) or ()
    )


async def usable_chat_key(cred, model, *, automatic=False, direct=False, redaction=False):
    if (
        not redaction
        and model is not None
        and key_stays_with_authz(
            cred,
            model.provider,
            getattr(model, "base_url", None),
            direct=direct and model.provider == "openai",
        )
    ):
        return ""
    if cred.definition_key == "openai_compatible":
        if not model or model.provider != "openai_compatible" or not model.base_url:
            return None
        return await _decrypt_api_key(
            cred, endpoint=model.base_url, automatic=automatic, redaction=redaction
        )
    return await _decrypt_api_key(cred, redaction=redaction)


async def _decrypt_api_key(
    cred: Credential, *, endpoint: str | None = None, automatic=False, redaction: bool = False
) -> str | None:
    """Decrypt and pluck out the conventional ``api_key`` / ``token`` field."""

    try:
        payload = (
            await open_values(cred, "redaction") if redaction else await open_values(cred, "run")
        )
    except Exception:
        logger.exception("LLM credential %s decryption failed", cred.id)
        return None
    if automatic and payload.get("image_model"):
        return None
    if endpoint and str(payload.get("base_url", "")).removesuffix("/") != endpoint.removesuffix(
        "/"
    ):
        return None
    api_key = payload.get("api_key") or payload.get("token")
    return str(api_key) if api_key else None


__all__ = ["resolve_llm_api_key_for_agent", "LLMCredentialRequiredError"]
