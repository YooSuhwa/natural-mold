"""R23 periods follow the membership writer even when nobody opens the room."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.authz.fake import FakeAuthz
from app.authz.grants import GrantRequest, GrantService, GrantTarget
from app.authz.org_context import OrgContext
from app.authz.resource_lifecycle import on_resource_created
from app.authz.service import AuthzService
from app.authz.service_types import AuthzMode
from app.models.organization import Organization, OrganizationMember, TenantMember
from app.models.organization_group import Group
from app.models.room import Room
from app.models.user import User
from app.services.room_membership import reconcile_room_members
from tests.authz.d04_support import seed_scope
from tests.authz.h08_flows import idp_installed, oidc_login
from tests.authz.h08_support import (
    DOMAIN,
    MockIdp,
    make_default_org,
    seed_connection,
    verified_domain,
)
from tests.authz.membership_sync_testkit import drain
from tests.authz.org_invitation_accept_fixture import pending_invitation
from tests.authz.test_org_groups_api import grant_admin
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.rooms.member_period_fixture import Projection, confirm, periods

if TYPE_CHECKING:
    from tests.authz.org_context_fixture import OrgFixture
    from tests.authz.tenant_members_fixture import TenantMembersFixture

pytest_plugins = ["tests.authz.org_context_fixture", "tests.authz.tenant_members_fixture"]


@pytest.fixture
def projection(monkeypatch: pytest.MonkeyPatch) -> Projection:
    # Keep post-commit delivery under test control, as when the FGA writer is offline.
    monkeypatch.setattr(runtime, "_current", AuthzService(FakeAuthz(), mode="enforce"))
    return Projection()


async def _group_room(
    db: AsyncSession, tenant_id: UUID, org_id: UUID, owner_id: UUID, group_id: UUID
) -> Room:
    room = Room(tenant_id=tenant_id, org_id=org_id, user_id=owner_id)
    db.add(room)
    await db.flush()
    await on_resource_created(db, room, mode="enforce")
    await GrantService().grant(
        db,
        OrgContext(org_id=org_id, tenant_id=tenant_id, user_id=owner_id),
        GrantTarget("room", room.id),
        GrantRequest("member", "group", group_id),
    )
    await db.commit()
    return room


async def _deliver(remote: Projection, *rooms: Room) -> None:
    await drain(remote)
    for room in rooms:
        assert await confirm(room, remote, datetime.now(UTC))


async def test_group_and_org_changes_rotate_periods_without_reading_room(
    db: AsyncSession, raw_client: AsyncClient, org_fixture: OrgFixture, projection: Projection
) -> None:
    await grant_admin(db, org_fixture)
    tenant, org = org_fixture.tenant, org_fixture.first
    group = await db.scalar(select(Group).where(Group.org_id == org))
    assert group is not None
    room = await _group_room(db, tenant, org, org_fixture.user.id, group.id)
    user = User(name="Member", email="room-member@example.test")
    db.add(user)
    await db.flush()
    db.add_all(
        [
            TenantMember(tenant_id=tenant, user_id=user.id),
            OrganizationMember(tenant_id=tenant, org_id=org, user_id=user.id),
        ]
    )
    await db.commit()
    members = f"/api/orgs/{org}/members"
    group_members = f"/api/orgs/{org}/groups/{group.id}/members"

    async def headers() -> dict[str, str]:
        current = await raw_client.get(members)
        assert current.status_code == 200, current.text
        return {**org_fixture.session.headers(), "If-Match": current.headers["etag"]}

    added = await raw_client.post(
        group_members, json={"user_id": str(user.id)}, headers=await headers()
    )
    assert added.status_code == 201, added.text
    assert await periods(room, user.id) == []
    projection.visible.update((f"user:{org_fixture.user.id}", f"user:{user.id}"))
    await _deliver(projection, room)
    assert (f"user:{user.id}", "member", f"group:{group.id}") in projection.tuples
    removed = await raw_client.delete(f"{group_members}/{user.id}", headers=await headers())
    assert removed.status_code == 204, removed.text
    [original] = await periods(room, user.id)
    assert original.ended_at is not None
    readded = await raw_client.post(
        group_members, json={"user_id": str(user.id)}, headers=await headers()
    )
    assert readded.status_code == 201, readded.text
    assert len(await periods(room, user.id)) == 1
    await _deliver(projection, room)
    for status in ("suspended", "active"):
        changed = await raw_client.patch(
            f"{members}/{user.id}", json={"status": status}, headers=await headers()
        )
        assert changed.status_code == 200, changed.text
        assert all(period.ended_at is not None for period in await periods(room, user.id))
    await _deliver(projection, room)

    first, second, current = await periods(room, user.id)
    assert first.ended_at is not None and second.ended_at is not None
    assert first.ended_at <= second.joined_at <= second.ended_at <= current.joined_at
    assert current.ended_at is None
    [owner] = await periods(room, org_fixture.user.id)
    assert owner.ended_at is None


@pytest.mark.parametrize(
    ("mode", "types"),
    [
        ("legacy", frozenset()),
        ("shadow", frozenset()),
        ("enforce", frozenset({"room"})),
        ("enforce", frozenset({"room", "agent"})),
    ],
)
async def test_accepted_group_invitation_requires_enabled_multiplayer_and_confirmation(
    db: AsyncSession,
    raw_client: AsyncClient,
    org_fixture: OrgFixture,
    projection: Projection,
    mode: AuthzMode,
    types: frozenset[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invitation = await pending_invitation(db, raw_client, org_fixture)
    room = await _group_room(
        db, org_fixture.tenant, org_fixture.first, org_fixture.user.id, invitation.group_id
    )
    service = AuthzService(FakeAuthz(), mode=mode, enforce_types=types)
    monkeypatch.setattr(runtime, "_current", service)
    await reconcile_room_members(db, room, authz=service)
    await db.commit()
    assert await periods(room, invitation.recipient_id) == []
    accepted = await raw_client.post(
        "/api/invitations/accept",
        json={"token": invitation.token},
        headers=invitation.session.headers(),
    )
    assert accepted.status_code == 200, accepted.text
    assert await periods(room, invitation.recipient_id) == []
    projection.visible.update((f"user:{org_fixture.user.id}", f"user:{invitation.recipient_id}"))
    if not (service.enforces("room") and service.enforces("agent")):
        await drain(projection)
        assert await periods(room, invitation.recipient_id) == []
        [owner] = await periods(room, org_fixture.user.id)
        assert owner.ended_at is None
        return
    await _deliver(projection, room)
    [period] = await periods(room, invitation.recipient_id)
    assert period.ended_at is None


async def test_company_member_suspension_rotates_owner_period_across_organizations(
    tenant_members_fixture: TenantMembersFixture, projection: Projection
) -> None:
    fixture = tenant_members_fixture
    db, tenant, uid = fixture.db, fixture.tenant.id, fixture.member.id
    rooms = []
    for slug in ("west", "east"):
        org = Organization(tenant_id=tenant, name=slug, slug=slug)
        db.add(org)
        await db.flush()
        db.add(OrganizationMember(tenant_id=tenant, org_id=org.id, user_id=uid))
        room = Room(tenant_id=tenant, org_id=org.id, user_id=uid)
        db.add(room)
        await db.flush()
        await on_resource_created(db, room, mode="enforce")
        await reconcile_room_members(db, room)
        rooms.append(room)
    await db.commit()
    projection.visible.add(f"user:{uid}")
    await _deliver(projection, *rooms)
    login = await fixture.login(fixture.admin)
    for status in ("suspended", "active"):
        changed = await fixture.client.patch(
            f"/api/tenants/{tenant}/members/{uid}",
            json={"status": status},
            headers=login.headers(await fixture.version()),
        )
        assert changed.status_code == 200, changed.text
        for room in rooms:
            [previous] = await periods(room, uid)
            assert previous.ended_at is not None
    await _deliver(projection, *rooms)
    for room in rooms:
        previous, current = await periods(room, uid)
        assert previous.ended_at is not None and previous.ended_at <= current.joined_at
        assert current.ended_at is None


async def test_oidc_jit_mapped_group_starts_one_room_period_on_sign_in(
    db: AsyncSession, raw_client: AsyncClient, projection: Projection
) -> None:
    await seed_scope(db)
    await make_default_org(db)
    await verified_domain(db)
    group = Group(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, name="Engineering")
    db.add(group)
    await db.flush()
    room = await _group_room(db, TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, group.id)
    mapping = {"eng": {"org_id": str(TEST_ORG_ID), "group_id": str(group.id)}}
    connection = await seed_connection(db, jit_enabled=True, group_role_mapping=mapping)
    for _ in range(2):
        with idp_installed(MockIdp(claims={"groups": ["eng"]})) as idp:
            response = await oidc_login(raw_client, idp, connection)
        assert response.status_code == 302 and "sso_error" not in response.headers["location"]
    user = await db.scalar(select(User).where(User.email == f"alice@{DOMAIN}"))
    assert user is not None
    assert await periods(room, user.id) == []
    projection.visible.update((f"user:{TEST_USER_ID}", f"user:{user.id}"))
    await _deliver(projection, room)
    assert (f"user:{user.id}", "member", f"group:{group.id}") in projection.tuples
    [period] = await periods(room, user.id)
    assert period.ended_at is None
