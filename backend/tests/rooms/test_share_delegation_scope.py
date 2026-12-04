"""Post-commit delegation checks on the generic grants and ownership HTTP routes."""

from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import delegation_sweep
from app.database import SessionTenant, tenant_session
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.organization import Tenant
from app.models.room import Room
from tests.authz.d04_support import AuthzSwitch, allow, authz
from tests.authz.e01_support import OTHER_USER_ID, add_agent, add_tool, base, seed
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.member_period_fixture import seed_confirmed_membership

__all__ = ["authz"]


@pytest.mark.parametrize(
    ("kind", "visible", "level", "expected_sessions"),
    [
        ("room", "can_view", "member", 0),
        ("agent", "can_run", "consumer", 1),
        ("tool", "can_use", "consumer", 1),
    ],
)
@pytest.mark.usefixtures("room_share_sessions")
async def test_share_revoke_and_transfer_revalidate_only_delegatable_targets(
    kind: str,
    visible: str,
    level: str,
    expected_sessions: int,
    db: AsyncSession,
    client: AsyncClient,
    authz: AuthzSwitch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed(db)
    if kind == "room":
        tenant = await db.get(Tenant, TEST_TENANT_ID)
        assert tenant is not None
        tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
        resource = Room(tenant_id=tenant.id, org_id=TEST_ORG_ID, user_id=TEST_USER_ID)
        db.add(resource)
        await seed_confirmed_membership(db, TEST_USER_ID, resource)
        await db.commit()
    elif kind == "agent":
        resource = await add_agent(db)
    else:
        resource = await add_tool(db)
    obj = f"{kind}:{resource.id}"
    authz.use(allow((visible, obj), ("can_share", obj), ("can_revoke", obj), ("can_govern", obj)))
    sessions: list[UUID] = []

    def scoped_session(tenant_id: UUID, maker: delegation_sweep.Maker | None) -> AsyncSession:
        sessions.append(tenant_id)
        return tenant_session(SessionTenant(tenant_id), maker=TestSession)

    monkeypatch.setattr(delegation_sweep, "_session", scoped_session)
    path = base(kind, resource.id)
    created = await client.post(
        f"{path}/grants",
        json={"principal": {"type": "user", "id": str(OTHER_USER_ID)}, "level": level},
    )
    if kind == "room":
        assert created.status_code == 202, created.text
        assert created.json()["projection_status"] == "pending"
    else:
        assert created.status_code == 201, created.text
        assert "projection_status" not in created.json()
    assert sessions == [TEST_TENANT_ID] * expected_sessions
    listed = await client.get(f"{path}/grants")
    assert listed.status_code == 200, listed.text
    [item] = listed.json()["items"]
    assert item["grant_id"] == created.json()["grant_id"]
    assert "projection_status" not in item

    sessions.clear()
    revoked = await client.delete(f"/api/grants/{created.json()['grant_id']}")
    assert revoked.status_code == 204, revoked.text
    assert sessions == [TEST_TENANT_ID] * expected_sessions

    sessions.clear()
    transferred = await client.post(f"{path}/transfer", json={"new_owner_id": str(OTHER_USER_ID)})
    assert transferred.status_code == 200, transferred.text
    assert sessions == [TEST_TENANT_ID] * expected_sessions
