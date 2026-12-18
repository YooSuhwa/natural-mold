"""Company and organization feature screens, and the user's own settings.

Every write goes through ``check_storable`` and leaves an audit event; the screens read the
change history back from those events.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import asdict, replace
from typing import Final
from uuid import UUID

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sandbox_controls
from app.authz import audit_actions
from app.authz.execution_mode import available, company_available
from app.authz.org_context import OrgContext
from app.authz.org_control import OrgControlContext, OrgControlTarget, load_org_write_control
from app.config import settings
from app.dependencies import CurrentUser
from app.feature_settings import (
    CHAT_EXECUTION_CONTRACT,
    CHAT_WORKSPACE,
    REGISTRY,
    Effective,
    Layer,
    Stored,
    allowed_above,
    check_storable,
    decide,
    limit_choices,
    limit_in_use,
    load_stored,
    stored_values,
    with_feature,
)
from app.models.audit_event import AuditEvent
from app.models.organization import Organization, Tenant
from app.models.user import User
from app.schemas.execution_timezone import TimezoneChoice
from app.schemas.feature_settings import (
    FeatureChange,
    FeatureRow,
    FeatureSettingsView,
    LimitRow,
    MySetting,
    MySettings,
    WorkspaceReadiness,
)
from app.services import audit_service
from app.services.goal_sandbox_personal import personal_workspace
from app.services.goal_sandbox_profile import workspace_readiness
from app.services.orgs.info import OrgMutationRequest
from app.services.orgs.versioning import bump_version
from app.services.orgs.versioning import require_current_version as require_org_version
from app.services.tenants.policies import TenantPolicyMutation
from app.services.tenants.versioning import bump_timestamp, require_current_version, utc_timestamp
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)

_HISTORY: Final = 20


def _rows(
    layer: Layer, stored: Stored, tenant: UUID, org: UUID | None = None
) -> tuple[FeatureRow, ...]:
    enabled = available(tenant, org) if org else company_available(tenant)
    rows = []
    for setting in REGISTRY.values():
        if layer not in setting.layers or not setting.is_switch:
            continue
        saved = stored.at(layer, setting)
        actual = decide(setting.key, stored)
        if setting.key == CHAT_EXECUTION_CONTRACT and not enabled:
            actual = Effective(setting.key, False, "operator", "operator", "operator_stop")
        rows.append(
            FeatureRow(
                **asdict(actual),
                stored=saved if isinstance(saved, bool) else None,
                own=saved
                if isinstance(saved, bool)
                else layer != setting.layers[0] or bool(stored.default_for(setting)),
                allowed_above=allowed_above(setting, layer, stored),
            )
        )
    return tuple(rows)


def _limits(layer: Layer, stored: Stored) -> tuple[LimitRow, ...]:
    rows = []
    for setting in REGISTRY.values():
        if layer not in setting.layers or setting.is_switch:
            continue
        saved = stored.at(layer, setting)
        state = asdict(decide(setting.key, stored))
        unused = limit_in_use(setting, stored)
        if unused is not None:
            state |= {"blocked_by": unused.blocked_by, "reason": f"requires:{unused.key}"}
        rows.append(
            LimitRow(
                **state,
                stored=saved if isinstance(saved, str) else None,
                choices=limit_choices(setting, layer, stored),
                applies_to=setting.applies_to,
                active=unused is None,
            )
        )
    return tuple(rows)


async def _history(
    db: AsyncSession, *, target_type: str, target_id: UUID, tenant_id: UUID
) -> tuple[FeatureChange, ...]:
    events = await db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.action == audit_actions.FEATURE_SETTING_UPDATE,
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.target_type == target_type,
            AuditEvent.target_id == str(target_id),
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(_HISTORY)
    )
    changes = []
    for event in events:
        detail = event.event_metadata or {}
        changes.append(
            FeatureChange(
                key=str(detail.get("key")),
                before=detail.get("before"),
                after=detail.get("after"),
                actor_email=event.actor_email_snapshot,
                at=utc_timestamp(event.created_at),
            )
        )
    return tuple(changes)


async def _workspace() -> WorkspaceReadiness | None:
    """Why reuse cannot run yet, read from the operator's measurement file (D2)."""
    if not settings.goal_sandbox_enabled:
        return None
    readiness, approved = await asyncio.to_thread(workspace_readiness)
    return WorkspaceReadiness(readiness=readiness, approved_packages=approved)


async def company_features(db: AsyncSession, tenant: Tenant) -> FeatureSettingsView:
    return FeatureSettingsView(
        features=_rows("company", stored_values(tenant.settings), tenant.id),
        limits=_limits("company", stored_values(tenant.settings)),
        history=await _history(db, target_type="tenant", target_id=tenant.id, tenant_id=tenant.id),
        updated_at=utc_timestamp(tenant.updated_at),
        workspace=await _workspace(),
    )


async def update_company_feature(
    mutation: TenantPolicyMutation,
    context: TenantAdminContext,
    key: str,
    value: bool | str | None,
) -> FeatureSettingsView:
    db = mutation.db
    fresh = await load_tenant_admin_context(
        db, context.actor, TenantAdminTarget(context.tenant.id, permission="can_manage_tenant")
    )
    tenant = fresh.tenant
    require_current_version(tenant.updated_at, mutation.expected_version)
    stored = stored_values(tenant.settings)
    after = check_storable(key, "company", value, stored)
    before = stored.at("company", REGISTRY[key])
    if before != after:
        tenant.settings = with_feature(tenant.settings, key, after)
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        await _audit(
            db,
            mutation.request,
            mutation.actor,
            target=("tenant", tenant.id, tenant.name),
            scope=(tenant.id, None),
            change=(key, before, after),
        )
    view = await company_features(db, tenant)
    await db.commit()
    return view


async def _org_stored(db: AsyncSession, organization: Organization) -> Stored:
    tenant_settings = await db.scalar(
        select(Tenant.settings).where(Tenant.id == organization.tenant_id)
    )
    return stored_values(
        tenant_settings,
        organization.settings,
        legacy_goal_org=organization.id in settings.conversation_goal_org_ids,
    )


async def organization_features(
    db: AsyncSession, organization: Organization
) -> FeatureSettingsView:
    stored = await _org_stored(db, organization)
    personal = await personal_workspace(db, organization)
    workspace = (
        WorkspaceReadiness(readiness="personal_docker", approved_packages=0)
        if personal
        else await _workspace()
    )
    if workspace is not None:
        stored = replace(
            stored,
            personal_workspace=personal,
            workspace_ready=(personal or workspace.readiness == "ready")
            and sandbox_controls.reuse_permitted(),
        )
    return FeatureSettingsView(
        features=_rows("organization", stored, organization.tenant_id, organization.id),
        limits=_limits("organization", stored),
        history=await _history(
            db,
            target_type="organization",
            target_id=organization.id,
            tenant_id=organization.tenant_id,
        ),
        updated_at=utc_timestamp(organization.updated_at),
        workspace=workspace,
    )


async def update_organization_feature(
    mutation: OrgMutationRequest,
    context: OrgControlContext,
    key: str,
    value: bool | str | None,
) -> FeatureSettingsView:
    db = mutation.db
    context = await load_org_write_control(
        db,
        context.actor,
        OrgControlTarget(context.organization.id, "can_manage_policy"),
        context.organization.tenant_id,
    )
    organization = context.organization
    require_org_version(organization, mutation.expected_version)
    stored = await _org_stored(db, organization)
    after = check_storable(key, "organization", value, stored)
    before = stored.at("organization", REGISTRY[key])
    updated = with_feature(organization.settings, key, after)
    if before != after or (key == CHAT_WORKSPACE and updated != organization.settings):
        organization.settings = updated
        bump_version(organization)
        await _audit(
            db,
            mutation.request,
            context.actor,
            target=("organization", organization.id, organization.name),
            scope=(organization.tenant_id, organization.id),
            change=(key, before, after),
        )
    view = await organization_features(db, organization)
    await db.commit()
    return view


async def _audit(
    db: AsyncSession,
    request: Request,
    actor: object,
    *,
    target: tuple[str, UUID, str],
    scope: tuple[UUID, UUID | None],
    change: tuple[str, object, object],
) -> None:
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=getattr(actor, "id", None),
        actor_email_snapshot=getattr(actor, "email", None),
        owner_user_id=getattr(actor, "id", None),
        action=audit_actions.FEATURE_SETTING_UPDATE,
        target_type=target[0],
        target_id=target[1],
        target_name_snapshot=target[2],
        outcome="success",
        request=request,
        tenant_id=scope[0],
        org_id=scope[1],
        metadata={"key": change[0], "before": change[1], "after": change[2]},
    )


def _mine(stored: Stored) -> MySettings:
    return MySettings(
        inbox_agent_sources_enabled=settings.inbox_agent_sources_enabled,
        steer_attachments_enabled=settings.chat_steer_attachments_enabled,
        settings=tuple(
            MySetting(
                **asdict(decide(setting.key, stored)),
                choices=setting.choices,
                editable="user" in setting.layers,
                stored=stored.at("user", setting) if "user" in setting.layers else None,
            )
            for setting in REGISTRY.values()
        ),
    )


async def my_settings(db: AsyncSession, context: OrgContext) -> MySettings:
    return _mine(await load_stored(db, context))


async def update_my_settings(
    db: AsyncSession,
    user: CurrentUser,
    context: OrgContext,
    values: Mapping[str, bool | str | None],
) -> MySettings:
    stored = await load_stored(db, context)
    row = await db.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return _mine(stored)
    preferences = dict(row.preferences or {})
    for key, value in values.items():
        checked = check_storable(key, "user", value, stored)
        if checked is None:
            preferences.pop(key, None)
        else:
            preferences[key] = checked
    row.preferences = preferences
    await db.commit()
    return _mine(replace(stored, user=preferences))


async def read_my_timezone(db: AsyncSession, context: OrgContext) -> TimezoneChoice:
    user = await db.get_one(User, context.user_id)
    return TimezoneChoice.model_validate(
        {"timezone": (user.preferences or {}).get("execution_timezone")}
    )


async def save_my_timezone(
    db: AsyncSession, context: OrgContext, payload: TimezoneChoice
) -> TimezoneChoice:
    user = await db.get_one(User, context.user_id, with_for_update=True, populate_existing=True)
    prefs = dict(user.preferences or {})
    if payload.timezone is None:
        prefs.pop("execution_timezone", None)
    else:
        prefs["execution_timezone"] = payload.timezone
    user.preferences = prefs
    await db.commit()
    return payload
