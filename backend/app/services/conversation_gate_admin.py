"""Read and update the company-owned conversation gate preferences under the tenant ETag."""

from datetime import datetime
from typing import get_args
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.audit_actions import CONVERSATION_GATE_POLICY_UPDATE
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.korean_detector import required_detector_ready
from app.conversation_gate.policy import (
    GatePolicy,
    company_gate_status,
    product_path_integrated,
    read_admission_policy,
)
from app.conversation_runs.site import (
    require_gate_capable_workers,
    require_room_control_capable_workers,
)
from app.exceptions import AppError
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateSettingsOut,
    ConversationGateUpdate,
    GatePath,
    PathStatus,
)
from app.services import audit_service
from app.services import conversation_gate_feedback as reviews
from app.services.conversation_run_queue_worker import _session_factory as queue_sessions
from app.services.tenants.versioning import bump_timestamp, require_current_version
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)


async def view(db: AsyncSession, tenant_id: UUID) -> ConversationGateSettingsOut:
    policy, room_only = await company_gate_status(db, tenant_id)
    await db.rollback()
    return await _view(policy, room_only=room_only)


async def _view(policy: GatePolicy, *, room_only: bool = False) -> ConversationGateSettingsOut:
    ready = (
        await required_detector_ready(policy.detector_version)
        if policy.mode != "off" and policy.required_detector == "kr_model"
        else None
    )
    effective: dict[GatePath, PathStatus] = {
        path: policy.path_status(path, required_detector_ready=ready) for path in get_args(GatePath)
    }
    if room_only:
        effective["web_ingress"] = effective["web_output"] = "not_applied"
        effective["agent_api"] = effective["other_web"] = "not_applied"
    if effective["web_ingress"] in ("observe", "enforce"):
        try:
            await require_gate_capable_workers(queue_sessions())
        except GateRejected as exc:
            if exc.reason != GateReason.WORKER_INCOMPATIBLE:
                raise
            effective["web_ingress"] = "paused"
    if effective["room_ingress"] in ("observe", "enforce"):
        try:
            await require_room_control_capable_workers(queue_sessions())
        except GateRejected as exc:
            if exc.reason != GateReason.WORKER_INCOMPATIBLE:
                raise
            effective["room_ingress"] = effective["room_output"] = "paused"
    return ConversationGateSettingsOut(
        configured=policy.config,
        effective=effective,
        required_detector_ready=ready,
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
    try:
        changes = changes.with_existing_options(tenant.settings.get(SETTINGS_KEY))
    except ValidationError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    pending = reviews.review_required(tenant)
    if pending and changes.web_mode == "enforce":
        if not (await reviews.summary(db, tenant)).can_enforce:
            raise AppError(
                "gate_review_required",
                "최근 2주간 확인 200건 이상, 틀림 2% 이하일 때 강제로 전환할 수 있습니다.",
                409,
            )
        if not changes.prohibit_original:
            changes = changes.model_copy(
                update={
                    "entity_actions": {
                        "PERSON": "observe",
                        "ADDRESS": "observe",
                        **changes.entity_actions,
                    }
                }
            )
    publish = changes.web_mode != "off" and product_path_integrated("web_ingress")
    if publish:
        await require_gate_capable_workers(queue_sessions())
        if product_path_integrated("room_ingress"):
            await require_room_control_capable_workers(queue_sessions())
    elif changes.web_mode != "off" and tenant.settings.get(WEB_PUBLISHED_KEY):
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    values = dict(tenant.settings)
    if pending and changes.web_mode != "enforce":
        values[reviews.PENDING] = True
    elif changes.web_mode == "enforce":
        values.pop(reviews.PENDING, None)
    tenant.settings = {
        **values,
        SETTINGS_KEY: changes.model_dump(mode="json", exclude_defaults=True),
        WEB_PUBLISHED_KEY: publish,
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.flush()
    policy = await read_admission_policy(db, tenant.id)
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
        metadata={"configured_mode": changes.web_mode, "policy_version": policy.version},
    )
    await db.commit()
    return await _view(policy)
