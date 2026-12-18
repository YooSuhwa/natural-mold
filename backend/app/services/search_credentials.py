"""Company-key dispatch. S0 controls the send fence, money and uncertain outcomes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import company_tier
from app.authz.execution_access import Pins, check_access
from app.authz.organization_execution_prefix import mark_org_writer
from app.chat_recovery.fence import RunFence, current_run_fence, lock_run_fence, open_run_session
from app.chat_recovery.identity import recovery_digest
from app.chat_recovery.search_dispatch import current_search_dispatch
from app.chat_recovery.search_dispatch import search_dispatch_scope as search_dispatch_scope
from app.config import settings
from app.credentials.boundary import open_values
from app.credentials.company_use import (
    company_credential_usable,
    designated_to,
    is_company_credential,
)
from app.models.credential import Credential
from app.models.execution_contract import ExecutionRequest
from app.models.organization import Organization, Tenant
from app.models.research_dispatch import ResearchAttempt, ResearchRun
from app.models.tool_request_plan import ToolRequestPlan
from app.schemas.search_settings import CompanySearch, SearchView
from app.services import research_search_policy as policy
from app.services.execution_contract import effects
from app.services.execution_contract.budget import Quote, reserve
from app.services.execution_contract.effects import _authorize_claim, _claim_locked
from app.services.execution_contract.identity import ContractError, digest
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.research_search_policy import Provider, SearchPolicyError
from app.services.tenants.versioning import utc_timestamp
from app.tenancy.limit_usage import Subject, period_of


def selection(tenant: Tenant) -> CompanySearch | None:
    config = tenant.settings.get("search_credentials")
    if config is None:
        return None
    try:
        if isinstance(config, dict):
            return CompanySearch.model_validate(config.get("tavily"))
    except ValidationError:
        pass
    raise SearchPolicyError("search_not_configured")


async def resolve_company_key(
    db: AsyncSession, tenant: Tenant, key_id: UUID, *, lock: bool
) -> Credential:
    key = await db.get(Credential, key_id, with_for_update=lock, populate_existing=True)
    if (
        not key
        or not is_company_credential(key, tenant.id)
        or key.definition_key != "tavily"
        or key.status != "active"
        or not key.is_system
        or key.allowed_hosts != ["api.tavily.com"]
    ):
        raise SearchPolicyError("search_not_configured")
    return key


async def policy_digest(db: AsyncSession, tenant: Tenant, org: Organization) -> str:
    version = None
    try:
        config = selection(tenant)
        if config and config.credential_id:
            row = await resolve_company_key(db, tenant, config.credential_id, lock=False)
            version = [row.connection_revision, await designated_to(db, row, org.id)]
    except SearchPolicyError:
        version = "unavailable"
    return recovery_digest(
        tenant.id,
        "company-search",
        [
            str(org.id),
            org.settings.get("research_search"),
            tenant.settings.get("search_credentials"),
            version,
        ],
    )


@dataclass
class ProviderUsage:
    credits: int | None = None


@dataclass(frozen=True)
class Prepared:
    version: str
    endpoint: str = field(repr=False)
    key: str = field(default="", repr=False)
    price: Decimal | None = None
    usage: ProviderUsage = field(default_factory=ProviderUsage, repr=False, compare=False)


async def prepare_credential(
    db: AsyncSession, subject: Subject, provider: Provider, *, lock: bool
) -> Prepared:
    tenant, permissions = await policy.authorized_policy(db, subject, lock=False)
    if not permissions or provider not in permissions.providers:
        raise SearchPolicyError("provider_disabled")
    org = await db.get_one(Organization, subject.org_id)
    version = await policy_digest(db, tenant, org)
    if provider == "searxng" and permissions.searxng_endpoint:
        return Prepared(version, permissions.searxng_endpoint)
    if provider != "tavily" or not settings.research_tavily_enabled:
        raise SearchPolicyError("provider_disabled")
    config = selection(tenant)
    if not config or not config.credential_id:
        raise SearchPolicyError("provider_disabled" if config else "search_not_configured")
    key = await resolve_company_key(db, tenant, config.credential_id, lock=lock)
    if not await designated_to(db, key, subject.org_id) or not await company_credential_usable(
        db,
        key,
        tenant_id=subject.tenant_id,
        org_id=subject.org_id,
        user_id=subject.user_id,
        company_search=True,
    ):
        raise SearchPolicyError("provider_disabled")
    if not config.unit_price or Decimal(config.unit_price.amount) <= 0:
        raise SearchPolicyError("price_required")
    try:
        value = (await open_values(key, "run")).get("api_key")
    except Exception:
        raise SearchPolicyError("search_key_unavailable") from None
    if not isinstance(value, str) or not value:
        raise SearchPolicyError("search_key_unavailable")
    return Prepared(
        version, "https://api.tavily.com/search", value, Decimal(config.unit_price.amount)
    )


@dataclass(frozen=True)
class Dispatch:
    attempt: UUID
    binding: Prepared
    amount: Decimal | None
    participant: UUID
    pins: Pins


async def reserve_dispatch(
    db: AsyncSession, fence: RunFence, subject: Subject, provider: Provider, payload: dict[str, Any]
) -> Dispatch:
    scope = current_search_dispatch()
    if not scope:
        raise SearchPolicyError("execution_path_unsupported")
    call = scope.call
    ctx = fence.tenant
    if (
        not call
        or not settings.research_company_keys
        or fence.contract_version != 1
        or not fence.company_search
        or (subject.user_id, subject.tenant_id, subject.org_id)
        != (ctx.user_id, ctx.tenant_id, ctx.org_id)
    ):
        raise SearchPolicyError("execution_path_unsupported")
    mark_org_writer(db)
    actor = await _authorize_claim(db, fence, None, call)
    if subject.agent_id != actor.actor_agent_id:
        raise SearchPolicyError("execution_path_unsupported")
    pins = Pins(ctx, fence.pins_for(actor.actor_agent_id if actor.parent_path_id else None))
    prepared = await prepare_credential(db, subject, provider, lock=True)
    plan = await db.get(ToolRequestPlan, actor.request_id)
    req = await db.get_one(
        ExecutionRequest, actor.request_id, with_for_update=True, populate_existing=True
    )
    if (
        not req.root_run_id
        or not plan
        or plan.search_version != 2
        or plan.search_digest != prepared.version
    ):
        raise SearchPolicyError("search_connection_changed")
    run = await db.get(ResearchRun, actor.request_id)
    if not run:
        db.add(
            ResearchRun(
                request_id=req.request_id,
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                run_id=req.root_run_id,
                policy_digest=prepared.version,
            )
        )
        await db.flush()
    elif run.policy_digest != prepared.version or run.run_id != req.root_run_id:
        raise SearchPolicyError("search_connection_changed")
    if provider == "tavily" and payload.get("search_depth", "basic") not in ("basic", "advanced"):
        raise SearchPolicyError("search_depth_unsupported")
    credits = (2 if payload.get("search_depth") == "advanced" else 1) if provider == "tavily" else 0
    query = recovery_digest(ctx.tenant_id, "search-query", payload)
    intent = effects.Intent(
        call.call_id,
        "search:" + query,
        "research",
        query,
        digest([provider, prepared.version, credits, call.tool_name]),
        "none",
        provider,
    )
    effect = await effects.plan_effect(db, actor, intent)
    amount = prepared.price * credits if prepared.price is not None else None
    if amount is not None:
        await reserve(db, effect, Quote(amount, prepared.version, provider, billing="company"))
    claim = await _claim_locked(
        db, actor, effect.effect_id, fence, intent.plan, pins, None, amount is not None
    )
    if not claim.send:
        raise SearchPolicyError("search_already_dispatched")
    tenant, permissions = await policy.authorized_policy(db, subject, lock=False)
    await policy.reserve_quota(db, subject, provider, tenant, permissions)
    db.add(
        ResearchAttempt(
            attempt_id=claim.attempt_id,
            request_id=req.request_id,
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            path_id=actor.path_id,
            provider=provider,
            query_digest=query,
            month_start=period_of(tenant.settings).start,
            credits=credits,
        )
    )
    if not settings.research_company_keys or (credits and not settings.research_tavily_enabled):
        raise SearchPolicyError("provider_disabled")
    scope.started = True
    await db.commit()
    return Dispatch(claim.attempt_id, prepared, amount, actor.participant_id, pins)


async def _finish(fence: RunFence, sent: Dispatch, *, success: bool) -> bool:
    async with open_run_session(fence) as db, db.begin():
        if not success:
            await reconcile(db, sent.attempt, Evidence("unknown", ""))
        elif sent.amount is not None:
            actual = sent.binding.usage.credits
            if (
                sent.binding.price is None
                or actual is None
                or actual < 0
                or actual * sent.binding.price > sent.amount
            ):
                await reconcile(db, sent.attempt, Evidence("unknown", ""))
                return False
            row = await db.get_one(ResearchAttempt, sent.attempt, with_for_update=True)
            row.credits = actual
            await reconcile(
                db,
                sent.attempt,
                Evidence("charged", str(sent.attempt)),
                (Line(sent.attempt, actual * sent.binding.price, datetime.now(UTC).date()),),
            )
        else:
            await reconcile(
                db,
                sent.attempt,
                Evidence("completed", str(sent.attempt), fence.tenant.user_id, "http_success"),
            )
    return success


@asynccontextmanager
async def dispatch(
    subject: Subject | None, provider: Provider, payload: dict[str, Any]
) -> AsyncIterator[Prepared]:
    from app.tools.definitions.search_transport import SearchUnavailable

    fence = current_run_fence()
    if not subject or not fence:
        raise SearchPolicyError("execution_path_unsupported")
    try:
        async with open_run_session(fence) as db:
            sent = await reserve_dispatch(db, fence, subject, provider, payload)
    except ContractError as error:
        raise SearchPolicyError("search_dispatch_blocked") from error
    try:
        yield sent.binding
    except SearchUnavailable as error:
        await _finish(fence, sent, success=False)
        if error.http_status is None:
            raise SearchPolicyError("search_outcome_unknown") from None
        raise
    except BaseException:
        await _finish(fence, sent, success=False)
        raise
    if not await _finish(fence, sent, success=True):
        raise SearchPolicyError("search_outcome_unknown")
    async with open_run_session(fence) as db:
        if not (await check_access(db, sent.participant, "publish", sent.pins)).allowed:
            raise SearchPolicyError("search_access_revoked")
        await lock_run_fence(db, fence)
        current = await prepare_credential(db, subject, provider, lock=False)
        if current.version != sent.binding.version:
            raise SearchPolicyError("search_connection_changed")


async def send_search(
    subject: Subject | None, provider: Provider, payload: dict[str, Any], client: httpx.AsyncClient
) -> dict[str, Any]:
    from app.tools.definitions.search_transport import provider_post

    async with dispatch(subject, provider, payload) as binding:
        if provider == "tavily":
            data = await provider_post(
                client,
                binding.endpoint,
                json={**payload, "include_usage": True},
                headers={"Authorization": f"Bearer {binding.key}"},
            )
            usage = data.get("usage")
            reported = usage.get("credits") if isinstance(usage, dict) else None
            if type(reported) is int and 0 <= reported <= 2:
                binding.usage.credits = reported
        else:
            data = await provider_post(client, binding.endpoint, data=payload)
    return data


async def company_search_view(db: AsyncSession, tenant: Tenant) -> SearchView:
    config = None
    count = 0
    try:
        config = selection(tenant)
        reason = "disabled" if config else "not_configured"
        if config and config.credential_id:
            key = await resolve_company_key(db, tenant, config.credential_id, lock=False)
            count = len(company_tier(tenant).credential_orgs.get(key.id, ()))
            reason = None if count else "not_designated"
    except SearchPolicyError:
        reason = "unavailable"
    return SearchView(
        mode=config.mode if config else None,
        credential_id=config.credential_id if config else None,
        unit_price=config.unit_price if config else None,
        configured=reason is None,
        reason=reason,
        designated_org_count=count,
        updated_at=utc_timestamp(tenant.updated_at),
    )
