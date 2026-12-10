"""An ordinary active organization member with Rooms enabled for HTTP tests."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.migrations.org_authz_v1.contracts import TENANT
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from tests.conftest import AuthSession, register_session

ROOMS = "/api/rooms"


@pytest.fixture
async def member(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AuthSession:
    monkeypatch.setattr(settings, "registration_policy", "default_org")
    monkeypatch.setattr(settings, "authz_mode", "legacy")
    session = await register_session(
        raw_client, email="rooms-member@example.com", name="Room member"
    )
    tenant = await db.get(Tenant, TENANT)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
    await db.commit()
    return session


async def room_events(db: AsyncSession) -> list[AuditEvent]:
    return list(
        await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.target_type == "room")
            .order_by(AuditEvent.created_at)
        )
    )
