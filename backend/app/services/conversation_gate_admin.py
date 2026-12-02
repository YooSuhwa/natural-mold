"""Read and update the company-owned conversation gate preferences under the tenant ETag."""

from datetime import datetime
from typing import get_args
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.audit_actions import CONVERSATION_GATE_POLICY_UPDATE
from app.conversation_gate.policy import read_admission_policy
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    ConversationGateSettingsOut,
    ConversationGateUpdate,
    GatePath,
)
from app.services import audit_service
from app.services.tenants.versioning import bump_timestamp, require_current_version
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)


async def view(db: AsyncSession, tenant_id: UUID) -> ConversationGateSettingsOut:
    policy = await read_admission_policy(db, tenant_id)
    return ConversationGateSettingsOut(
        configured=policy.config,
        effective={path: policy.path_status(path) for path in get_args(GatePath)},
        policy_version=policy.version,
        updated_at=datetime.fromisoformat(policy.tenant_etag.strip('"')),
    )


async def update(
    db: AsyncSession,
    context: TenantAdminContext,
    changes: ConversationGateUpdate,
    expected_version: str | None,
) -> ConversationGateSettingsOut:
    fresh = await load_tenant_admin_context(
        db, context.actor, TenantAdminTarget(context.tenant.id, permission="can_manage_tenant")
    )
    tenant = fresh.tenant
    require_current_version(tenant.updated_at, expected_version)
    tenant.settings = {**tenant.settings, SETTINGS_KEY: changes.model_dump(mode="json")}
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.flush()
    result = await view(db, tenant.id)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=context.actor.id,
        owner_user_id=context.actor.id,
        tenant_id=tenant.id,
        target_type="tenant",
        target_id=tenant.id,
        request_id_override=str(uuid4()),
        action=CONVERSATION_GATE_POLICY_UPDATE,
        outcome="success",
        metadata={"configured_mode": changes.web_mode, "policy_version": result.policy_version},
    )
    await db.commit()
    return result
