"""Room sharing through the generic grant, access and ownership HTTP endpoints."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.grant_validation import GrantRequest, GrantTarget, check_request
from app.authz.outbox import process_outbox
from app.authz.resource_lifecycle import on_resource_created
from app.authz.service import AuthzService
from app.authz.service_types import AuthzMode
from app.database import platform_sessions
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.notification import Notification
from app.models.organization import OrganizationMember, Tenant, TenantMember, TenantRoleGrant
from app.models.room import Room
from app.models.user import User
from tests.authz.d04_support import AuthzSwitch, Unavailable, allow, authz
from tests.authz.e01_support import (
    FOREIGN_USER_ID,
    OTHER_ORG_ID,
    OTHER_USER_ID,
    TEST_ORG_ID,
    TEST_USER_ID,
    THIRD_USER_ID,
    add_agent,
    add_group,
    add_member,
    add_tool,
    audit_event,
    base,
    grants,
    make_admin,
    seed,
)
from tests.authz.f03_support import GraphFake
from tests.authz.h01_support import PATH as ACCESS_REQUESTS
from tests.authz.h01_support import acting_as, tuples
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession
from tests.rooms.member_period_fixture import Projection, source_changed

__all__ = ["authz"]

pytestmark = pytest.mark.usefixtures("room_share_sessions")


async def _enable_rooms(db: AsyncSession, enabled: bool) -> None:
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, enabled)
    await db.commit()


async def _confirm_viewers(db: AsyncSession, room: Room, *viewers: UUID) -> None:
    """Run the real outbox and period worker after the route queued this room."""
    assert room.user_id is not None
    await db.refresh(room, ["membership_check_at"])
    assert room.membership_check_at is not None
    remote = Projection(visible={f"user:{uid}" for uid in (room.user_id, *viewers)})
    await process_outbox(
        platform_sessions("authz.outbox_drain", maker=TestSession),
        remote,
        authz=AuthzService(remote, mode="enforce"),
    )
    await db.refresh(room, ["membership_check_at"])
    assert room.membership_check_at is None


async def _new_room(db: AsyncSession, org_id: UUID, owner: UUID) -> Room:
    row = Room(tenant_id=TEST_TENANT_ID, org_id=org_id, user_id=owner)
    db.add(row)
    await on_resource_created(db, row, mode="enforce")
    await source_changed(db, row, Projection(), datetime.now(UTC))
    await _confirm_viewers(db, row)
    return row


@pytest.fixture
async def room(db: AsyncSession, request: pytest.FixtureRequest) -> Room:
    await seed(db)
    await _enable_rooms(db, True)
    return await _new_room(db, TEST_ORG_ID, getattr(request, "param", TEST_USER_ID))


def _permissions(room: Room, *permissions: str) -> frozenset[tuple[str, str, str]]:
    return allow(*[(permission, f"room:{room.id}") for permission in permissions])


def _share(principal_type: str, principal: UUID, level: str = "member") -> dict[str, object]:
    return {"principal": {"type": principal_type, "id": str(principal)}, "level": level}


def _pending(response: Response) -> None:
    assert response.status_code == 202, response.text
    assert response.json()["projection_status"] == "pending"


async def test_room_shares_survive_round_trip_and_can_be_revoked_individually(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch, test_app: FastAPI
) -> None:
    await add_member(db, THIRD_USER_ID)
    obj = f"room:{room.id}"
    graph = GraphFake(
        allowed=set(
            _permissions(room, "can_view", "can_share", "can_revoke")
            | tuples(OTHER_USER_ID, ("can_view", obj))
            | tuples(THIRD_USER_ID, ("can_view", obj))
        )
    )
    authz.use(client=graph)
    group = await add_group(db, members=(THIRD_USER_ID,))
    path = base("room", room.id)
    deadline = (datetime.now(UTC) + timedelta(days=3)).replace(microsecond=0)
    body = {**_share("user", OTHER_USER_ID), "expires_at": deadline.isoformat()}
    created = await client.post(f"{path}/grants", json=body)
    assert created.status_code == 201, created.text
    assert created.json()["projection_status"] == "confirmed"
    direct = created.json()["grant_id"]
    with acting_as(test_app, OTHER_USER_ID):
        detail = await client.get(f"/api/rooms/{room.id}")
        assert detail.status_code == 200, detail.text
    repeat = await client.post(f"{path}/grants", json=body)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["grant_id"] == direct
    assert repeat.json()["projection_status"] == "confirmed"
    grouped = await client.post(f"{path}/grants", json=_share("group", group, "editor"))
    assert grouped.status_code == 201, grouped.text
    assert grouped.json()["projection_status"] == "confirmed"
    group_grant = grouped.json()["grant_id"]
    with acting_as(test_app, THIRD_USER_ID):
        detail = await client.get(f"/api/rooms/{room.id}")
        assert detail.status_code == 200, detail.text

    listed = await client.get(f"{path}/grants")
    assert listed.status_code == 200, listed.text
    entries = {item["grant_id"]: item for item in listed.json()["items"]}
    assert set(entries) == {direct, group_grant}
    assert datetime.fromisoformat(entries[direct]["expires_at"]) == deadline
    access = await client.get(f"{path}/access")
    assert access.status_code == 200, access.text
    assert {
        (item["principal"]["id"], item["source"], item["level"]) for item in access.json()["items"]
    } == {
        (str(TEST_USER_ID), "owner", "owner"),
        (str(OTHER_USER_ID), "direct", "member"),
        (str(group), "group", "editor"),
    }

    revoked = await client.delete(f"/api/grants/{direct}")
    assert revoked.status_code == 204, revoked.text
    [remaining] = await grants(room.id, state="active")
    assert str(remaining.id) == group_grant


async def test_room_access_lists_company_governors_only_in_the_current_organization(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch
) -> None:
    for admin_id in (OTHER_USER_ID, FOREIGN_USER_ID):
        db.add(TenantRoleGrant(tenant_id=TEST_TENANT_ID, user_id=admin_id, role="admin"))
    await db.commit()
    authz.use(_permissions(room, "can_view", "can_revoke"))
    access = await client.get(f"{base('room', room.id)}/access")
    assert access.status_code == 200, access.text
    assert {(row["source"], row["principal"]["id"]) for row in access.json()["items"]} == {
        ("owner", str(TEST_USER_ID)),
        ("governance", str(OTHER_USER_ID)),
    }


async def test_room_rejects_nonmembers_blanket_and_agent_subjects_and_other_resource_levels(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch
) -> None:
    agent = await add_agent(db)
    tool = await add_tool(db)
    foreign_group = await add_group(db, org=OTHER_ORG_ID)
    authz.use(
        _permissions(room, "can_view", "can_share")
        | allow(
            ("cap_share_org_wide", f"organization:{TEST_ORG_ID}"),
            ("can_share", f"tool:{tool.id}"),
            ("can_use", f"tool:{tool.id}"),
        )
    )
    path = f"{base('room', room.id)}/grants"
    for body in (
        _share("user", FOREIGN_USER_ID),
        _share("group", foreign_group),
        _share("organization", TEST_ORG_ID),
        _share("agent", agent.id),
        _share("user", OTHER_USER_ID, "viewer"),
        _share("user", OTHER_USER_ID, "consumer"),
    ):
        result = await client.post(path, json=body)
        assert result.status_code == 422, (body, result.text)
    tool_result = await client.post(
        f"{base('tool', tool.id)}/grants", json=_share("user", OTHER_USER_ID)
    )
    assert tool_result.status_code == 422, tool_result.text
    request = await client.post(
        ACCESS_REQUESTS,
        json={"resource_type": "room", "resource_id": str(room.id), "level": "editor"},
    )
    assert request.status_code == 422, request.text
    assert await grants(room.id) == []
    assert await grants(tool.id) == []
    assert await grants(agent.id) == []


@pytest.mark.parametrize("suspended_at", ["user", "tenant", "organization"])
async def test_room_cannot_invite_or_transfer_to_an_inactive_user(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch, suspended_at: str
) -> None:
    if suspended_at == "user":
        user = await db.get(User, OTHER_USER_ID)
        assert user is not None
        user.is_active = False
    elif suspended_at == "tenant":
        tenant_member = await db.get(TenantMember, (TEST_TENANT_ID, OTHER_USER_ID))
        assert tenant_member is not None
        tenant_member.status = "suspended"
    else:
        org_member = await db.get(OrganizationMember, (TEST_ORG_ID, OTHER_USER_ID))
        assert org_member is not None
        org_member.status = "removed"
    await db.commit()
    authz.use(_permissions(room, "can_view", "can_share", "can_govern"))
    path = base("room", room.id)
    invite = await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID))
    assert invite.status_code == 422, invite.text
    transfer = await client.post(f"{path}/transfer", json={"new_owner_id": str(OTHER_USER_ID)})
    assert transfer.status_code == 422, transfer.text
    assert await grants(room.id) == []
    await db.refresh(room)
    assert room.user_id == TEST_USER_ID


@pytest.mark.parametrize(
    ("mode", "types"),
    [
        ("legacy", frozenset()),
        ("shadow", frozenset()),
        ("enforce", frozenset({"room"})),
        ("enforce", frozenset({"agent"})),
    ],
)
@pytest.mark.parametrize("enabled", [True, False])
async def test_generic_sharing_stays_closed_in_single_user_modes(
    client: AsyncClient,
    db: AsyncSession,
    room: Room,
    authz: AuthzSwitch,
    test_app: FastAPI,
    mode: AuthzMode,
    types: frozenset[str],
    enabled: bool,
) -> None:
    allowed = _permissions(room, "can_view", "can_share", "can_revoke", "can_govern")
    obj = f"room:{room.id}"
    recipients = tuples(OTHER_USER_ID, ("can_view", obj))
    authz.use(client=GraphFake(allowed=set(allowed | recipients)))
    path = base("room", room.id)
    shared = await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID))
    assert shared.status_code == 201, shared.text
    assert shared.json()["projection_status"] == "confirmed"
    grant_id = shared.json()["grant_id"]
    service = authz.use(allowed, mode=mode)
    service.enforce_types = types
    if not enabled:
        await _enable_rooms(db, False)
    for actor_id, expected in ((TEST_USER_ID, 403), (OTHER_USER_ID, 404)):
        with acting_as(test_app, actor_id):
            results = (
                await client.get(f"{path}/grants"),
                await client.get(f"{path}/access"),
                await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID, "manager")),
                await client.delete(f"/api/grants/{grant_id}"),
                await client.post(f"{path}/transfer", json={"new_owner_id": str(OTHER_USER_ID)}),
            )
        assert all(r.status_code == expected for r in results), [
            (r.status_code, r.text) for r in results
        ]
    [kept] = await grants(room.id, state="active")
    assert str(kept.id) == grant_id
    await db.refresh(room)
    assert room.user_id == TEST_USER_ID


@pytest.mark.parametrize(
    ("role", "read_status", "share_status", "transfer_status"),
    [
        ("owner", 200, 403, 403),
        ("manager", 200, 403, 403),
        ("governor", 200, 404, 403),
        ("member", 403, 403, 403),
        ("outsider", 404, 404, 404),
    ],
)
async def test_routine_disable_preserves_existing_access_management_without_broadening_authority(
    client: AsyncClient,
    db: AsyncSession,
    room: Room,
    authz: AuthzSwitch,
    test_app: FastAPI,
    role: str,
    read_status: int,
    share_status: int,
    transfer_status: int,
) -> None:
    await add_member(db, THIRD_USER_ID)
    path = base("room", room.id)
    target = await add_group(db)
    obj = f"room:{room.id}"
    allowed = _permissions(room, "can_view", "can_share") | tuples(OTHER_USER_ID, ("can_view", obj))
    authz.use(client=GraphFake(allowed=set(allowed)))
    # A real, independently revocable grant stays available to each actor under test.
    group_body = _share("group", target)
    granted = await client.post(f"{path}/grants", json=group_body)
    assert granted.status_code == 201, granted.text
    assert granted.json()["projection_status"] == "confirmed"
    group_grant = granted.json()["grant_id"]
    if role in ("member", "manager"):
        personal = await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID, role))
        assert personal.status_code == 201, personal.text
        assert personal.json()["projection_status"] == "confirmed"
    elif role == "governor":
        await make_admin(db, OTHER_USER_ID)
    before = {row.id: row.relation for row in await grants(room.id, state="active")}
    await _enable_rooms(db, False)
    actor = TEST_USER_ID if role == "owner" else OTHER_USER_ID
    # Even stale broad OpenFGA allows cannot exceed this actor's effective database role.
    authz.use(
        tuples(actor, *((p, obj) for p in ("can_view", "can_share", "can_revoke", "can_govern")))
    )
    with acting_as(test_app, actor):
        acl = await client.get(f"{path}/access")
        listed = await client.get(f"{path}/grants")
        assert acl.status_code == listed.status_code == read_status, (acl.text, listed.text)
        if read_status == 200:
            assert acl.json()["my_permissions"] == ["can_revoke"]
            assert {row["grant_id"] for row in listed.json()["items"]} == {str(i) for i in before}

        group_role_change = _share("group", target, "manager")
        for body in (group_body, group_role_change, _share("user", THIRD_USER_ID)):
            share = await client.post(f"{path}/grants", json=body)
            assert share.status_code == share_status, share.text
            if role in ("owner", "manager"):
                assert share.json()["error"]["code"] == "ROOM_READ_ONLY"
        transfer = await client.post(f"{path}/transfer", json={"new_owner_id": str(THIRD_USER_ID)})
        assert transfer.status_code == transfer_status, transfer.text
        if role in ("owner", "governor"):
            assert transfer.json()["error"]["code"] == "ROOM_READ_ONLY"
        await db.refresh(room)
        assert room.user_id == TEST_USER_ID
        assert {row.id: row.relation for row in await grants(room.id, state="active")} == before

        revoked = await client.delete(f"/api/grants/{group_grant}")
        expected_revoke = 204 if read_status == 200 else read_status
        assert revoked.status_code == expected_revoke, revoked.text
    expected_grants = set(before)
    if expected_revoke == 204:
        expected_grants.remove(UUID(group_grant))
        event = await audit_event(room.id, "grant.revoke")
        assert event.event_metadata is not None
        assert event.event_metadata["governance"] is (role == "governor")
    assert {row.id for row in await grants(room.id, state="active")} == expected_grants


async def test_archived_room_access_list_exposes_only_revocation_for_the_owner(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch
) -> None:
    authz.use(_permissions(room, "can_view", "can_share", "can_revoke", "can_govern"))
    path = base("room", room.id)
    shared = await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID))
    _pending(shared)
    room.archived_at = datetime.now(UTC)
    await db.commit()
    acl = await client.get(f"{path}/access")
    assert acl.status_code == 200, acl.text
    assert acl.json()["my_permissions"] == ["can_revoke"]
    assert {row["grant_id"] for row in acl.json()["items"]} == {None, shared.json()["grant_id"]}


async def test_retained_room_allows_self_revoke_and_hides_foreign_room(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch, test_app: FastAPI
) -> None:
    path = base("room", room.id)
    authz.use(_permissions(room, "can_view", "can_share"))
    shared = await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID))
    _pending(shared)
    await _confirm_viewers(db, room, OTHER_USER_ID)
    foreign = await _new_room(db, OTHER_ORG_ID, FOREIGN_USER_ID)
    await _enable_rooms(db, False)
    authz.use(
        tuples(OTHER_USER_ID, ("can_view", f"room:{room.id}"), ("can_view", f"room:{foreign.id}"))
    )
    with acting_as(test_app, OTHER_USER_ID):
        foreign_path = base("room", foreign.id)
        requests = (
            await client.get(f"{foreign_path}/grants"),
            await client.get(f"{foreign_path}/access"),
            await client.post(f"{foreign_path}/grants", json=_share("user", TEST_USER_ID)),
            await client.post(
                f"{foreign_path}/transfer", json={"new_owner_id": str(OTHER_USER_ID)}
            ),
        )
        assert all(response.status_code == 404 for response in requests)
        revoke = await client.delete(f"/api/grants/{shared.json()['grant_id']}")
        assert revoke.status_code == 204, revoke.text
    assert await grants(room.id, state="active") == []
    assert await grants(foreign.id) == []
    await db.refresh(foreign)
    assert foreign.user_id == FOREIGN_USER_ID


@pytest.mark.parametrize("room", [OTHER_USER_ID], indirect=True)
async def test_room_sharing_authorization_hides_unseen_rooms_and_fails_closed(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch, test_app: FastAPI
) -> None:
    path = f"{base('room', room.id)}/grants"
    await add_member(db, THIRD_USER_ID)
    body = _share("user", THIRD_USER_ID)
    authz.use()
    hidden = await client.post(path, json=body)
    assert hidden.status_code == 404, hidden.text
    authz.use(mode="legacy")
    hidden_single_user = await client.post(path, json=body)
    assert hidden_single_user.status_code == 404, hidden_single_user.text
    obj = f"room:{room.id}"
    allowed = tuples(OTHER_USER_ID, ("can_share", obj), ("can_view", obj)) | _permissions(
        room, "can_view"
    )
    authz.use(allowed)
    direct_member = _share("user", TEST_USER_ID)
    with acting_as(test_app, OTHER_USER_ID):
        invite = await client.post(path, json=direct_member)
        _pending(invite)
        pending_retry = await client.post(path, json=direct_member)
        _pending(pending_retry)
        assert pending_retry.json()["grant_id"] == invite.json()["grant_id"]

    unconfirmed_detail = await client.get(f"/api/rooms/{room.id}")
    assert unconfirmed_detail.status_code == 404, unconfirmed_detail.text
    with acting_as(test_app, THIRD_USER_ID):
        hidden_revoke = await client.delete(f"/api/grants/{invite.json()['grant_id']}")
        absent_revoke = await client.delete(f"/api/grants/{uuid4()}")
        assert hidden_revoke.status_code == absent_revoke.status_code == 404
        assert hidden_revoke.json() == absent_revoke.json()
    authz.use(_permissions(room, "can_view"))
    unconfirmed = await client.post(path, json=body)
    assert unconfirmed.status_code == 404, unconfirmed.text
    await _confirm_viewers(db, room, TEST_USER_ID)
    authz.use(allowed)
    with acting_as(test_app, OTHER_USER_ID):
        confirmed_retry = await client.post(path, json=direct_member)
    assert confirmed_retry.status_code == 200, confirmed_retry.text
    assert confirmed_retry.json()["projection_status"] == "confirmed"
    assert confirmed_retry.json()["grant_id"] == invite.json()["grant_id"]
    confirmed_detail = await client.get(f"/api/rooms/{room.id}")
    assert confirmed_detail.status_code == 200, confirmed_detail.text
    visible = await client.post(path, json=body)
    assert visible.status_code == 403, visible.text
    authz.use(client=Unavailable())
    unavailable = await client.post(path, json=body)
    assert unavailable.status_code == 503, unavailable.text
    [membership] = await grants(room.id, state="active")
    assert membership.principal_id == TEST_USER_ID


async def test_room_owner_transfer_removes_redundant_grant_and_can_retain_manager(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch
) -> None:
    service = authz.use(_permissions(room, "can_view", "can_share", "can_govern"))
    service.enforce_types = frozenset({"room", "agent"})
    path = base("room", room.id)
    shared = await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID, "member"))
    _pending(shared)
    body = {"new_owner_id": str(OTHER_USER_ID), "keep_manager": True}
    transferred = await client.post(f"{path}/transfer", json=body)
    assert transferred.status_code == 200, transferred.text
    result = transferred.json()
    assert result["owner_id"] == str(OTHER_USER_ID)
    assert result["previous_owner_id"] == str(TEST_USER_ID)
    [kept] = await grants(room.id, state="active")
    assert (kept.principal_id, kept.relation, str(kept.id)) == (
        TEST_USER_ID,
        "manager",
        result["manager_grant_id"],
    )
    await db.refresh(room)
    assert room.user_id == OTHER_USER_ID
    event = await audit_event(room.id, "ownership.transfer")
    assert event.event_metadata is not None
    assert event.event_metadata["reason"] == "owner_transfer"
    generic_notice = await db.scalar(
        select(Notification.id).where(
            Notification.target_type == "room",
            Notification.target_id == room.id,
            Notification.kind.in_(("grant.received", "ownership.transferred")),
        )
    )
    assert generic_notice is None


async def test_manager_can_share_a_room_but_cannot_transfer_its_owner(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch, test_app: FastAPI
) -> None:
    await add_member(db, THIRD_USER_ID)
    path = base("room", room.id)
    obj = f"room:{room.id}"
    authz.use(_permissions(room, "can_view", "can_share"))
    manager = await client.post(f"{path}/grants", json=_share("user", OTHER_USER_ID, "manager"))
    _pending(manager)
    await _confirm_viewers(db, room, OTHER_USER_ID)

    authz.use(tuples(OTHER_USER_ID, ("can_view", obj), ("can_share", obj)))
    with acting_as(test_app, OTHER_USER_ID):
        invite = await client.post(f"{path}/grants", json=_share("user", THIRD_USER_ID))
        transfer = await client.post(f"{path}/transfer", json={"new_owner_id": str(THIRD_USER_ID)})
    _pending(invite)
    assert transfer.status_code == 403, transfer.text
    await db.refresh(room)
    assert room.user_id == TEST_USER_ID


@pytest.mark.parametrize("room", [OTHER_USER_ID], indirect=True)
async def test_governance_transfer_without_room_view_records_a_fixed_reason(
    client: AsyncClient, db: AsyncSession, room: Room, authz: AuthzSwitch
) -> None:
    await add_member(db, THIRD_USER_ID)
    await make_admin(db, TEST_USER_ID)
    authz.use(_permissions(room, "can_govern"))
    path = f"{base('room', room.id)}/transfer"
    body = {"new_owner_id": str(THIRD_USER_ID)}
    custom = await client.post(path, json={**body, "reason": "arbitrary body"})
    assert custom.status_code == 422, custom.text
    own = await client.post(path, json={"new_owner_id": str(TEST_USER_ID)})
    assert own.status_code == 422, own.text
    transferred = await client.post(path, json=body)
    assert transferred.status_code == 200, transferred.text
    await db.refresh(room)
    assert room.user_id == THIRD_USER_ID
    event = await audit_event(room.id, "ownership.transfer")
    assert event.event_metadata is not None
    assert event.event_metadata["governance"] is True
    assert event.event_metadata["reason"] == "governance_transfer"


@pytest.mark.parametrize(
    ("kind", "level"),
    [("tool", "member"), ("agent", "member"), ("room", "consumer"), ("room", "viewer")],
)
def test_core_grant_validation_keeps_room_levels_scoped_to_rooms(kind: str, level: str) -> None:
    target = GrantTarget(kind, TEST_ORG_ID)
    request = GrantRequest(level, "user", OTHER_USER_ID)
    with pytest.raises(AppError) as caught:
        check_request(target, request)
    assert caught.value.code == "grant_invalid"
    assert caught.value.details == {"reason": "relation"}
