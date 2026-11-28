"""``GET|PUT /api/tenants/{tenant_id}/policies`` (plan 9.7, S05).

The company publication policy (E-09) and the company audit retention (E-08, 14.1);
reading needs company membership, writing ``can_manage_tenant`` with the tenant
``updated_at`` as ``If-Match``. Shortening the audit retention without ``confirm=true``
saves nothing and returns the number of audit rows the next sweep would delete.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Request
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.model_refusal import RETRY_SETTING, retry_from_settings
from app.authz import audit_actions
from app.dependencies import CurrentUser
from app.exceptions import ValidationError
from app.marketplace.tenant_publication_policy import publish_policy, with_publish_policy
from app.models.model import Model
from app.models.organization import Tenant
from app.schemas.retention import AUDIT_SETTING, RetentionPreview, audit_retention_days
from app.schemas.tenant_publication import (
    ModelRefusalRetry,
    TenantPolicies,
    TenantPoliciesUpdate,
)
from app.services import audit_service
from app.services.company_execution_settings import execution_settings, store_execution_settings
from app.services.retention.targets import count, expired_audit, expired_guardrail_events
from app.services.tenants.versioning import bump_timestamp, require_current_version, utc_timestamp
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)


@dataclass(frozen=True, slots=True)
class TenantPolicyMutation:
    db: AsyncSession
    request: Request
    expected_version: str | None
    actor: CurrentUser


def refusal_retry(tenant: Tenant) -> ModelRefusalRetry:
    stored = retry_from_settings(tenant.settings)
    return ModelRefusalRetry(mode=stored.mode, providers=tuple(sorted(stored.providers)))


async def _checked_refusal_retry(
    db: AsyncSession, tenant: Tenant, requested: ModelRefusalRetry
) -> ModelRefusalRetry:
    """``requested`` in stored form; a provider outside the company's models is refused.

    A refused request resent to another provider leaves for that provider, so only one whose
    models the company already uses may be named.
    """
    if requested.mode != "allowed_providers":
        return ModelRefusalRetry(mode=requested.mode)
    names = tuple(sorted(set(requested.providers)))
    if not names:
        raise ValidationError(
            "MODEL_REFUSAL_RETRY_PROVIDERS_REQUIRED", "허용할 제공사를 하나 이상 골라 주세요"
        )
    known = set(
        await db.scalars(
            select(Model.provider)
            .where(or_(Model.tenant_id.is_(None), Model.tenant_id == tenant.id))
            .distinct()
        )
    )
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValidationError(
            "MODEL_REFUSAL_RETRY_PROVIDER_UNKNOWN",
            "회사에서 쓰는 모델의 제공사만 고를 수 있습니다: " + ", ".join(unknown),
        )
    return ModelRefusalRetry(mode=requested.mode, providers=names)


def tenant_policies(tenant: Tenant, preview: RetentionPreview | None = None) -> TenantPolicies:
    return TenantPolicies(
        marketplace_tenant_publish=publish_policy(tenant),
        audit_retention_days=audit_retention_days(tenant.settings),
        model_refusal_retry=refusal_retry(tenant),
        execution=execution_settings(tenant),
        updated_at=utc_timestamp(tenant.updated_at),
        preview=preview,
    )


async def _audit(
    mutation: TenantPolicyMutation, tenant: Tenant, action: str, change: tuple[object, object]
) -> None:
    await audit_service.record_event(
        mutation.db,
        actor_type="user",
        actor_user_id=mutation.actor.id,
        actor_email_snapshot=mutation.actor.email,
        owner_user_id=mutation.actor.id,
        action=action,
        target_type="tenant",
        target_id=tenant.id,
        target_name_snapshot=tenant.name,
        outcome="success",
        request=mutation.request,
        tenant_id=tenant.id,
        metadata={"tenant_id": str(tenant.id), "before": change[0], "after": change[1]},
    )


async def update_tenant_policies(
    mutation: TenantPolicyMutation, context: TenantAdminContext, payload: TenantPoliciesUpdate
) -> TenantPolicies:
    db = mutation.db
    fresh = await load_tenant_admin_context(
        db, context.actor, TenantAdminTarget(context.tenant.id, permission="can_manage_tenant")
    )
    tenant = fresh.tenant
    require_current_version(tenant.updated_at, mutation.expected_version)
    publish = (publish_policy(tenant), payload.marketplace_tenant_publish)
    days_before = audit_retention_days(tenant.settings)
    days = (days_before, payload.audit_retention_days or days_before)
    retry_before = refusal_retry(tenant)
    retry = (
        retry_before,
        retry_before
        if payload.model_refusal_retry is None
        else await _checked_refusal_retry(db, tenant, payload.model_refusal_retry),
    )
    previous = execution_settings(tenant)
    updated = previous.merged_with(payload.execution)
    if (
        publish[0] == publish[1]
        and days[0] == days[1]
        and retry[0] == retry[1]
        and previous == updated
    ):
        return tenant_policies(tenant)
    if days[1] < days[0] and not payload.confirm:
        now = datetime.now(UTC)
        expired = await count(db, expired_audit(tenant.id, days[1], now))
        guardrail = await count(db, expired_guardrail_events(tenant.id, days[1], now))
        result = tenant_policies(
            tenant, RetentionPreview(audit_events=expired, guardrail_events=guardrail)
        )
        await db.rollback()
        return result
    try:
        if publish[0] != publish[1]:
            with_publish_policy(tenant, publish[1])
            await _audit(mutation, tenant, audit_actions.POLICY_MARKETPLACE_PUBLISH_UPDATE, publish)
        if days[0] != days[1]:
            tenant.settings = {**(tenant.settings or {}), AUDIT_SETTING: days[1]}
            await _audit(mutation, tenant, audit_actions.POLICY_RETENTION_UPDATE, days)
        if retry[0] != retry[1]:
            stored = retry[1].model_dump(mode="json")
            tenant.settings = {**(tenant.settings or {}), RETRY_SETTING: stored}
            change = (retry[0].model_dump(mode="json"), stored)
            await _audit(mutation, tenant, audit_actions.POLICY_MODEL_REFUSAL_RETRY_UPDATE, change)
        if updated != previous:
            store_execution_settings(tenant, updated)
            await _audit(
                mutation,
                tenant,
                audit_actions.POLICY_EXECUTION_UPDATE,
                (previous.model_dump(mode="json"), updated.model_dump(mode="json")),
            )
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        result = tenant_policies(tenant)
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        raise
    return result
