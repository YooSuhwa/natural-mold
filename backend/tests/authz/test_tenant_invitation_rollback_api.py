"""Late company invitation signup failures roll back every new fact."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.models.audit_event import AuditEvent
from app.models.organization import TenantMember, TenantRoleGrant
from app.models.user import User
from app.services import audit_service
from tests.authz.tenant_invitation_fixture import seed_tenant_invitation

if TYPE_CHECKING:
    from tests.authz.org_context_fixture import OrgFixture

pytest_plugins = ["tests.authz.org_context_fixture"]


async def test_late_audit_failure_rolls_back_user_membership_role_and_consumption(
    db: AsyncSession,
    raw_client: AsyncClient,
    org_fixture: OrgFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invitation, token = await seed_tenant_invitation(
        db,
        tenant_id=org_fixture.tenant,
        created_by=org_fixture.user.id,
        email="rollback-company@example.com",
    )

    record_event = audit_service.record_event
    attempted: list[str] = []
    written: list[UUID] = []

    async def fail_role_audit(session: AsyncSession, *, action: str, **fields: Any) -> AuditEvent:
        attempted.append(action)
        assert fields["tenant_id"] == org_fixture.tenant
        assert fields["company_only"] is True
        if action == "tenant.role_grant":
            raise AppError(code="conflict", message="controlled late failure", status=409)
        row = await record_event(session, action=action, **fields)
        await session.flush()
        written.append(row.id)
        return row

    monkeypatch.setattr(audit_service, "record_event", fail_role_audit)
    result = await raw_client.post(
        "/api/auth/register",
        json={
            "email": "rollback-company@example.com",
            "password": "correct horse",
            "name": "Rollback",
            "invitation_token": token,
        },
    )
    assert result.status_code == 409
    assert attempted == ["tenant.invitation_accept", "tenant.member_add", "tenant.role_grant"]
    assert len(written) == 2
    assert await db.scalar(select(AuditEvent.id).where(AuditEvent.id.in_(written))) is None
    assert (
        await db.scalar(select(User.id).where(User.email == "rollback-company@example.com")) is None
    )
    assert (
        await db.scalar(
            select(func.count())
            .select_from(TenantMember)
            .where(TenantMember.tenant_id == org_fixture.tenant)
        )
        == 1
    )
    assert (
        await db.scalar(
            select(func.count())
            .select_from(TenantRoleGrant)
            .where(TenantRoleGrant.tenant_id == org_fixture.tenant)
        )
        == 0
    )
    await db.refresh(invitation)
    assert invitation.status == "pending" and invitation.accepted_at is None
