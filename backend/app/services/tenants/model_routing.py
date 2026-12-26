from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz import audit_actions
from app.authz.company_catalog import company_tier, model_scope, stored_policy
from app.authz.conversation_run_scope import run_parent_conversation_scope
from app.exceptions import AppError
from app.llm_gateway.routing import SETTING, Tier, stored_routing
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_metrics import ConversationRunMetrics
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.spend_event import SpendEvent
from app.schemas.model_routing import (
    ModelRoutingSummary,
    ModelRoutingUpdate,
    ModelRoutingView,
    RoutingModel,
    RoutingOrganization,
    TierCount,
)
from app.services.tenants.catalog_common import TenantCatalogMutation, lock_for_write, record
from app.services.tenants.versioning import bump_timestamp, require_current_version, utc_timestamp


async def read_routing(db: AsyncSession, tenant: Tenant) -> ModelRoutingView:
    orgs = (
        await db.scalars(
            select(Organization)
            .where(Organization.tenant_id == tenant.id, Organization.status == "active")
            .order_by(Organization.name, Organization.id)
        )
    ).all()
    org_policies = {org.id: stored_policy(org.settings) for org in orgs}
    models = await db.scalars(
        select(Model)
        .where(
            model_scope(tenant.id),
            Model.kind == "chat",
            Model.is_visible.is_(True),
            Model.retires_on.is_(None) | (Model.retires_on > datetime.now(UTC).date()),
        )
        .order_by(Model.display_name, Model.id)
    )
    company = company_tier(tenant)
    candidates: list[RoutingModel] = []
    for model in models:
        source = "company" if model.tenant_id else "platform"
        if not company.offers("model", model.id, source, available=model.is_visible):
            continue
        allowed = tuple(
            org_id
            for org_id, policy in org_policies.items()
            if company.reaches("model", model.id, source, org_id)
            and policy.enabled_for("model", model.id)
        )
        if allowed:
            candidates.append(
                RoutingModel(
                    id=model.id, name=model.display_name, provider=model.provider, org_ids=allowed
                )
            )
    policy = stored_routing(tenant.settings)
    return ModelRoutingView(
        mode=policy.mode,
        light_model_id=policy.light_model_id,
        heavy_model_id=policy.strong_model_id,
        classifier_model_id=policy.classifier_model_id,
        org_ids=policy.org_ids,
        organizations=tuple(RoutingOrganization(id=org.id, name=org.name) for org in orgs),
        models=tuple(candidates),
        updated_at=utc_timestamp(tenant.updated_at),
        version=policy.version,
    )


async def update_routing(
    mutation: TenantCatalogMutation,
    tenant_id: UUID,
    payload: ModelRoutingUpdate,
    expected_version: str | None,
) -> ModelRoutingView:
    db = mutation.db
    tenant = (await lock_for_write(mutation, tenant_id)).tenant
    require_current_version(tenant.updated_at, expected_version)
    view = await read_routing(db, tenant)
    previous = stored_routing(tenant.settings)
    policy = payload.policy(previous)
    active = {org.id for org in view.organizations}
    targets = set(policy.org_ids) if policy.org_ids else active
    if not targets <= active:
        raise AppError(
            code="validation_error", message="적용할 조직을 다시 선택하세요.", status=422
        )
    eligible = {model.id for model in view.models if targets and targets <= set(model.org_ids)}
    selected = (policy.light_model_id, policy.strong_model_id, policy.classifier_model_id)
    if any(mid is not None and mid not in eligible for mid in selected):
        raise AppError(
            code="validation_error",
            message="선택한 조직에서 사용할 수 있는 채팅 모델을 선택하세요.",
            status=422,
        )
    if policy == previous:
        return view
    policy = policy.model_copy(update={"version": previous.version + 1})
    saved = policy.model_dump(mode="json")
    tenant.settings = {**(tenant.settings or {}), SETTING: saved}
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await record(
        mutation,
        tenant,
        audit_actions.TENANT_CATALOG_UPDATE,
        ("tenant", tenant.id, tenant.name),
        {"change": SETTING, "before": previous.model_dump(mode="json"), "after": saved},
    )
    result = await read_routing(db, tenant)
    await db.commit()
    return result


def _estimated_savings(rates: object, usage: ConversationRunMetrics | None) -> Decimal | None:
    if not isinstance(rates, dict) or not usage or not usage.usage_complete:
        return None
    if usage.prompt_tokens is None or usage.completion_tokens is None:
        return None
    read = usage.cache_read_tokens or 0
    write = usage.cache_creation_tokens or 0
    plain = max(0, usage.prompt_tokens - read - write)
    return (
        plain * Decimal(rates["input"])
        + usage.completion_tokens * Decimal(rates["output"])
        + read * Decimal(rates["read"])
        + write * Decimal(rates["write"])
    )


async def routing_summary(db: AsyncSession, tenant_id: UUID, days: int) -> ModelRoutingSummary:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = await db.stream(
        select(ConversationRun.model_routing, ConversationRunMetrics)
        .join(Conversation, run_parent_conversation_scope())
        .options(
            load_only(
                ConversationRunMetrics.usage_complete,
                ConversationRunMetrics.prompt_tokens,
                ConversationRunMetrics.completion_tokens,
                ConversationRunMetrics.cache_creation_tokens,
                ConversationRunMetrics.cache_read_tokens,
            )
        )
        .outerjoin(ConversationRunMetrics, ConversationRunMetrics.run_id == ConversationRun.id)
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.source == "ui",
            ConversationRun.model_routing.is_not(None),
            ConversationRun.created_at >= since.replace(tzinfo=None),
        )
        .execution_options(yield_per=500)
    )
    counts: Counter[tuple[Tier, str]] = Counter()
    saved = Decimal(0)
    priced = 0
    async for note, metrics in rows:
        if not note or note["reason"].startswith("retired"):
            continue
        counts[note["tier"], note["reason"]] += 1
        amount = _estimated_savings(note.get("price_delta"), metrics)
        if amount is not None:
            saved += amount
            priced += 1
    classifier = await db.scalar(
        select(func.sum(SpendEvent.cost_usd)).where(
            SpendEvent.tenant_id == tenant_id,
            SpendEvent.purpose == "model_routing",
            SpendEvent.created_at >= since,
        )
    )
    return ModelRoutingSummary(
        runs=counts.total(),
        by_tier=[
            TierCount(tier=tier, reason=reason, runs=count)
            for (tier, reason), count in sorted(counts.items())
        ],
        priced_runs=priced,
        saved_usd=float(saved),
        classifier_usd=float(classifier or 0),
    )
