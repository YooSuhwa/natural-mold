"""``GET /api/tenants/{tenant_id}/audit-events`` company activity (plan 9.7, 14.1, S26; H-03).

Company admins and auditors (``can_view_tenant_audit``) page the company's events with
an optional organization filter and see client IP / user agent. Non-members get 404,
members without the role 403. Daily CSV/JSON export (14.1, Q23) is not part of this route.
"""

import re
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.audit_actions import CONVERSATION_GATE_POLICY_UPDATE
from app.authz.policies import SELF, authz_policy
from app.database import bind_tenant
from app.dependencies import CurrentUser, get_current_user, get_db
from app.routers.audit_filters import AuditFilters, audit_filters, list_scoped
from app.schemas.audit import AuditEventPageResponse, AuditEventResponse
from app.services.audit_listing import AuditScopeFilter
from app.services.audit_service import ADMISSION_ACTIONS, admission_audit_metadata
from app.tenancy.context import TenantContext, resolve_tenant_context
from app.tenancy.permissions import require_tenant_permission

router = APIRouter(prefix="/api/tenants/{tenant_id}/audit-events", tags=["company administration"])


async def tenant_audit_context(
    tenant_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TenantContext:
    context = await resolve_tenant_context(db, user, tenant_id)
    require_tenant_permission(context, "can_view_tenant_audit")
    await bind_tenant(db, context)
    return context


@router.get("", response_model=AuditEventPageResponse)
@authz_policy(SELF)
async def list_tenant_audit_events(
    org_id: uuid.UUID | None = Query(default=None),
    view: Literal["detail", "summary"] = Query(default="detail"),
    filters: AuditFilters = Depends(audit_filters),
    context: TenantContext = Depends(tenant_audit_context),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> AuditEventPageResponse:
    scope = AuditScopeFilter(tenant_id=context.tenant_id, org_id=org_id)
    page = await list_scoped(db, user, filters, scope, mask_client=False)
    if view == "summary":
        return AuditEventPageResponse(
            items=[_company_summary(event) for event in page.items],
            next_cursor=page.next_cursor,
        )
    return page


def _company_summary(event: AuditEventResponse) -> AuditEventResponse:
    """The settings list shares typed identities and operations, including for historical rows."""
    metadata = {}
    if event.action == CONVERSATION_GATE_POLICY_UPDATE and event.metadata:
        version = event.metadata.get("policy_version")
        mode = event.metadata.get("configured_mode")
        if isinstance(version, str) and re.fullmatch("[a-f0-9]{64}", version):
            metadata["policy_version"] = version
        if mode in ("off", "observe", "enforce"):
            metadata["configured_mode"] = mode
    elif event.action in ADMISSION_ACTIONS and event.metadata:
        metadata = admission_audit_metadata(event.metadata)
    return AuditEventResponse(
        id=event.id,
        actor_type=event.actor_type,
        actor_user_id=event.actor_user_id,
        action=event.action,
        target_type=event.target_type,
        metadata=metadata or None,
        outcome=event.outcome,
        created_at=event.created_at,
    )
