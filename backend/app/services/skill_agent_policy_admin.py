from dataclasses import asdict
from datetime import datetime

from app.exceptions import AppError
from app.services.guardrails_admin import CompanyMutation, _audit
from app.services.tenants.versioning import bump_timestamp, parse_version, utc_timestamp
from app.skills.intake import agent_policy
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)


async def update(
    mutation: CompanyMutation, context: TenantAdminContext, enabled: bool
) -> tuple[agent_policy.AgentPolicy, datetime]:
    db = mutation.db
    fresh = await load_tenant_admin_context(
        db, mutation.actor, TenantAdminTarget(context.tenant.id, permission="can_manage_tenant")
    )
    tenant = fresh.tenant
    if not mutation.expected_version:
        raise AppError("version_required", "최신 설정을 먼저 불러와 주세요.", 428)
    if parse_version(mutation.expected_version, quoted=True) != utc_timestamp(tenant.updated_at):
        raise AppError("stale_version", "설정이 바뀌었습니다. 다시 확인해 주세요.", 412)
    if not isinstance(tenant.settings, dict):
        raise AppError("invalid_policy", "회사 설정을 먼저 복구해 주세요.", 409)
    before = agent_policy.read(tenant.settings)
    if before.invalid or enabled != before.enabled:
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        revision = before.revision + 1
        if before.invalid and not before.revision:
            revision = int(tenant.updated_at.timestamp() * 1_000_000)
        tenant.settings = {
            **tenant.settings,
            agent_policy.SETTING: {"enabled": enabled, "revision": revision},
        }
        await _audit(
            db,
            mutation.request,
            mutation.actor,
            tenant.id,
            "skill_agent_evaluation.policy_changed",
            ("tenant", tenant.id, tenant.name),
            asdict(before),
            asdict(agent_policy.read(tenant.settings)),
        )
    result = agent_policy.read(tenant.settings), tenant.updated_at
    await db.commit()
    return result
