"""Room membership audits accompany the durable grant change in the same transaction."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.grants import GrantRequest, GrantService, GrantTarget
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.models.room import Room
from tests.authz.d04_support import AuthzSwitch, allow, authz
from tests.authz.e01_support import (
    OTHER_USER_ID,
    THIRD_USER_ID,
    add_group,
    add_member,
    base,
    make_admin,
    seed,
)
from tests.authz.e02_support import remove, seed_admin
from tests.authz.h01_support import acting_as, tuples
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.member_period_fixture import seed_confirmed_membership

__all__ = ["authz"]


async def _make_room(db: AsyncSession, owner: UUID) -> UUID:
    room = Room(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=owner,
        name="A synthetic confidential title",
        purpose="A synthetic confidential purpose",
    )
    db.add(room)
    await seed_confirmed_membership(db, owner, room)
    await db.commit()
    return room.id


@pytest.fixture
async def room_id(db: AsyncSession, authz: AuthzSwitch) -> UUID:
    await seed(db)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
    room_id = await _make_room(db, TEST_USER_ID)
    permissions = ("can_view", "can_share", "can_revoke", "can_govern")
    authz.use(allow(*[(permission, f"room:{room_id}") for permission in permissions]))
    return room_id


async def _events(db: AsyncSession, room_id: UUID) -> list[AuditEvent]:
    result = await db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.target_id == str(room_id),
            AuditEvent.action.startswith("room."),
        )
        .order_by(AuditEvent.created_at, AuditEvent.id)
    )
    rows = list(result)
    for row in rows:
        assert (row.org_id, row.tenant_id) == (TEST_ORG_ID, TEST_TENANT_ID)
        assert (row.target_type, row.outcome) == ("room", "success")
        assert row.reason_message is None
        assert row.actor_label is None
        assert row.actor_email_snapshot is None
        assert row.target_name_snapshot is None
        assert row.owner_email_snapshot is None
    return rows


def _terms(grant: str, member: UUID, source: str, role: str, reason: str) -> dict[str, object]:
    return {
        "grant_id": grant,
        "principal_id": str(member),
        "source": source,
        "role": role,
        "reason": reason,
    }


@pytest.mark.parametrize("source", ["direct", "group"])
@pytest.mark.usefixtures("room_share_sessions")
async def test_http_grant_retries_and_role_changes_record_one_room_action(
    db: AsyncSession, client: AsyncClient, room_id: UUID, source: str
) -> None:
    kind = "user" if source == "direct" else "group"
    member = OTHER_USER_ID if source == "direct" else await add_group(db, members=(OTHER_USER_ID,))
    url = f"{base('room', room_id)}/grants"
    body = {"principal": {"type": kind, "id": str(member)}, "level": "member"}
    added = await client.post(url, json=body)
    assert added.status_code == 202, added.text
    assert added.json()["projection_status"] == "pending"
    first = added.json()["grant_id"]
    retry = await client.post(url, json=body)
    assert retry.status_code == 202, retry.text
    assert retry.json() == added.json()
    changed = await client.post(url, json={**body, "level": "editor"})
    assert changed.status_code == 202, changed.text
    assert changed.json()["projection_status"] == "pending"
    current = changed.json()["grant_id"]
    assert current != first
    repeated = await client.post(url, json={**body, "level": "editor"})
    assert repeated.status_code == 202, repeated.text
    assert repeated.json() == changed.json()
    assert (await client.delete(f"/api/grants/{current}")).status_code == 204
    assert (await client.delete(f"/api/grants/{current}")).status_code == 404

    rows = await _events(db, room_id)
    assert [(row.action, row.event_metadata) for row in rows] == [
        ("room.member_add", _terms(first, member, source, "member", "shared")),
        (
            "room.member_role_change",
            {
                **_terms(current, member, source, "editor", "role_changed"),
                "previous_role": "member",
            },
        ),
        ("room.member_remove", _terms(current, member, source, "editor", "revoked")),
    ]
    assert {(row.actor_type, row.actor_user_id) for row in rows} == {("user", TEST_USER_ID)}
    generic = list(
        await db.scalars(
            select(AuditEvent.action)
            .where(AuditEvent.target_id == str(room_id), AuditEvent.action.startswith("grant."))
            .order_by(AuditEvent.created_at)
        )
    )
    assert generic == ["grant.create", "grant.revoke", "grant.create", "grant.revoke"]


async def test_expiry_uses_the_worker_actor_and_superseded_or_retried_deadlines_are_quiet(
    db: AsyncSession, room_id: UUID
) -> None:
    ctx = unit_context(TEST_USER_ID)
    now = datetime.now(UTC).replace(microsecond=0)
    deadline = now + timedelta(days=1)
    renewal = deadline + timedelta(days=1)
    service = GrantService(clock=lambda: now)
    target = GrantTarget("room", room_id)
    request = GrantRequest("member", "user", OTHER_USER_ID, expires_at=deadline)
    created = await service.grant(db, ctx, target, request)
    grant_id = created.grant.id
    await db.commit()
    request = GrantRequest("member", "user", OTHER_USER_ID, expires_at=renewal)
    for _ in range(2):
        await service.grant(db, ctx, target, request)
        await db.commit()
    assert await GrantService(clock=lambda: deadline).expire(db, grant_id) is None
    worker = GrantService(clock=lambda: renewal)
    assert await worker.expire(db, grant_id) is not None
    await db.commit()
    assert await worker.expire(db, grant_id) is None
    rows = await _events(db, room_id)
    assert [row.action for row in rows] == [
        "room.member_add",
        "room.member_expiry_change",
        "room.member_expire",
    ]
    _, changed, expired = rows
    assert changed.event_metadata == _terms(
        str(grant_id), OTHER_USER_ID, "direct", "member", "expiry_changed"
    )
    assert expired.event_metadata == _terms(
        str(grant_id), OTHER_USER_ID, "direct", "member", "expired"
    )
    assert (expired.actor_type, expired.actor_user_id) == ("system", None)


async def test_room_grant_rollback_does_not_leave_a_success_audit(
    db: AsyncSession, room_id: UUID
) -> None:
    await GrantService().grant(
        db,
        unit_context(TEST_USER_ID),
        GrantTarget("room", room_id),
        GrantRequest("member", "user", OTHER_USER_ID),
    )
    await db.flush()
    assert [row.action for row in await _events(db, room_id)] == ["room.member_add"]
    await db.rollback()
    assert await _events(db, room_id) == []


@pytest.mark.parametrize("who", ["self_revoke", "governance_revoke", "system_revoke"])
@pytest.mark.usefixtures("room_share_sessions")
async def test_revoke_reason_distinguishes_the_actual_actor(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    authz: AuthzSwitch,
    room_id: UUID,
    who: str,
) -> None:
    result = await client.post(
        f"{base('room', room_id)}/grants",
        json={"principal": {"type": "user", "id": str(OTHER_USER_ID)}, "level": "member"},
    )
    assert result.status_code == 202, result.text
    assert result.json()["projection_status"] == "pending"
    grant_id = result.json()["grant_id"]
    actor = None
    if who == "system_revoke":
        service = GrantService()
        change = await service.revoke_as_system(
            db,
            UUID(grant_id),
            audit={"memo": "synthetic confidential body", "governance": "unvalidated flag"},
        )
        assert change is not None
        await db.commit()
        assert await service.revoke_as_system(db, UUID(grant_id)) is None
        generic = (
            await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.target_id == str(room_id), AuditEvent.action == "grant.revoke"
                )
            )
        ).one()
        assert generic.event_metadata is not None
        assert "memo" not in generic.event_metadata and "governance" not in generic.event_metadata
    else:
        actor = OTHER_USER_ID if who == "self_revoke" else THIRD_USER_ID
        permission = "can_view" if who == "self_revoke" else "can_revoke"
        if who == "governance_revoke":
            await add_member(db, actor)
            await make_admin(db, actor)
        authz.use(tuples(actor, (permission, f"room:{room_id}")))
        if who == "self_revoke":
            with acting_as(test_app, actor):
                pending = await client.delete(f"/api/grants/{grant_id}")
            assert pending.status_code == 404, pending.text
            room = await db.get(Room, room_id)
            assert room is not None
            await seed_confirmed_membership(db, actor, room)
            await db.commit()
        with acting_as(test_app, actor):
            response = await client.delete(f"/api/grants/{grant_id}")
        assert response.status_code == 204, response.text
    added, revoked = await _events(db, room_id)
    assert (added.action, revoked.action) == ("room.member_add", "room.member_remove")
    assert (revoked.actor_type, revoked.actor_user_id) == (
        "system" if actor is None else "user",
        actor,
    )
    assert revoked.event_metadata == _terms(grant_id, OTHER_USER_ID, "direct", "member", who)


async def test_exiting_member_settlement_audits_its_fixed_reason_and_actual_actor(
    db: AsyncSession, client: AsyncClient
) -> None:
    await seed_admin(db)
    owned = await _make_room(db, OTHER_USER_ID)
    shared = await _make_room(db, TEST_USER_ID)
    change = await GrantService().grant(
        db,
        unit_context(TEST_USER_ID),
        GrantTarget("room", shared),
        GrantRequest("member", "user", OTHER_USER_ID),
    )
    grant_id = change.grant.id
    await db.commit()
    result = await remove(
        client,
        {
            "reason": "synthetic sensitive employee exit note",
            "resolutions": [
                {
                    "resource_type": "room",
                    "resource_id": str(owned),
                    "new_owner_id": str(THIRD_USER_ID),
                }
            ],
        },
    )
    assert result.status_code == 200, result.text
    [transfer] = await _events(db, owned)
    assert (transfer.action, transfer.actor_user_id) == ("room.ownership_transfer", TEST_USER_ID)
    assert transfer.event_metadata == {
        "previous_owner_id": str(OTHER_USER_ID),
        "new_owner_id": str(THIRD_USER_ID),
        "keep_manager": False,
        "reason": "member_exit",
    }
    _, withdrawn = await _events(db, shared)
    assert (withdrawn.action, withdrawn.actor_user_id) == ("room.member_remove", TEST_USER_ID)
    assert withdrawn.event_metadata == _terms(
        str(grant_id), OTHER_USER_ID, "direct", "member", "member_exit"
    )
