"""Version-only checks between detached inspection and the first durable web write."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_lock_cursor import LockClass
from app.authz.organization_execution_proof import live_proof
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import Admitted
from app.conversation_gate.korean_detector import (
    legacy_pin_matches_current_origin,
    pinned_detector_version,
)
from app.conversation_gate.policy import GatePolicy
from app.guardrails.templates import parse_ref
from app.models.guardrail_template import GuardrailTemplate
from app.models.organization import Tenant
from app.schemas.conversation_gate import WEB_PUBLISHED_KEY
from app.services.tenants.versioning import etag


def locked_web_publication(db: AsyncSession, tenant_id: UUID) -> tuple[bool, str]:
    """The execution prefix refreshed this tenant and holds it through the receipt commit."""
    execution = live_proof(db)
    tenant = execution.cursor.held_row(LockClass.TENANT, tenant_id) if execution else None
    if not isinstance(tenant, Tenant) or not isinstance(tenant.settings, dict):
        raise GateRejected(GateReason.STALE_POLICY)
    published = tenant.settings.get(WEB_PUBLISHED_KEY, False)
    if type(published) is not bool:
        raise GateRejected(GateReason.STALE_POLICY)
    return published, etag(tenant.updated_at)


async def recheck_web_versions(
    db: AsyncSession, admitted: Admitted, *, tenant_version: str, published: bool
) -> None:
    policy = admitted.policy
    attested = policy is not None and policy.matches_ingress_read(admitted.policy_version)
    if not published:
        if attested and policy and (policy.mode != "off" or policy.tenant_etag != tenant_version):
            raise GateRejected(GateReason.STALE_POLICY)
        return
    if (
        policy is None
        or policy.mode == "off"
        or admitted.inspection_status != "complete"
        or not attested
        or policy.tenant_etag != tenant_version
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    await recheck_policy_dependencies(db, policy)


async def recheck_policy_dependencies(db: AsyncSession, policy: GatePolicy) -> None:
    """Pin detector configuration and a mutable company template through commit."""
    await recheck_detector_version(db, policy)
    ref = parse_ref(policy.template_ref) if policy.template_ref else None
    if ref and ref[0] == "company":
        template_version = await db.scalar(
            select(GuardrailTemplate.published_version)
            .where(
                GuardrailTemplate.id == UUID(ref[1]),
                GuardrailTemplate.tenant_id == policy.tenant_id,
                GuardrailTemplate.status == "published",
            )
            .with_for_update(read=True)
        )
        if template_version is None or template_version != policy.published_version:
            raise GateRejected(GateReason.STALE_POLICY)


async def recheck_detector_version(
    db: AsyncSession, policy: GatePolicy, *, historical: bool = False
) -> None:
    if policy.required_detector != "kr_model":
        return
    current = await pinned_detector_version(db, lock=True)
    if current != policy.detector_version and not (
        historical and legacy_pin_matches_current_origin(policy.detector_version, current)
    ):
        raise GateRejected(GateReason.STALE_POLICY)
