"""Rooms keep an active human owner across organization exits and account erasure."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from app.services.user_service import delete_user
from tests.authz.d04_support import AuthzSwitch, allow, authz
from tests.authz.e01_support import (
    FOREIGN_USER_ID,
    OTHER_USER_ID,
    TEST_USER_ID,
    THIRD_USER_ID,
    audit_event,
    base,
    grants,
)
from tests.authz.e02_support import MEMBERS, SCOPE, delete, remove, seed_admin
from tests.authz.f03_support import GraphFake
from tests.authz.h01_support import acting_as, tuples
from tests.rooms.member_period_fixture import seed_confirmed_membership

__all__ = ["authz"]


def _transfer(room_id: UUID, new_owner: UUID) -> dict[str, str]:
    return {"resource_type": "room", "resource_id": str(room_id), "new_owner_id": str(new_owner)}


async def test_settlement_transfers_open_and_archived_rooms_atomically(
    db: AsyncSession, client: AsyncClient
) -> None:
    await seed_admin(db)
    now = datetime.now(UTC)
    active = Room(
        **SCOPE, user_id=OTHER_USER_ID, name="Private project title", purpose="Private text"
    )
    archived = Room(**SCOPE, user_id=OTHER_USER_ID, archived_at=now)
    deleted = Room(**SCOPE, user_id=OTHER_USER_ID, deleted_at=now)
    db.add_all([active, archived, deleted])
    await db.commit()

    response = await client.get(f"{MEMBERS}/{OTHER_USER_ID}/exit-preview")
    assert response.status_code == 200, response.text
    assert "Private" not in response.text
    preview = response.json()["owned"]
    assert {(r["resource_id"], r["archived"]) for r in preview} == {
        (str(active.id), False),
        (str(archived.id), True),
    }
    assert all(r["resource_type"] == "room" and r["name"] is None for r in preview)
    assert all(r["transferable"] and not r["can_transfer_now"] for r in preview)
    refused = await delete(client)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "resource_transfer_required"
    assert set(refused.json()["error"]["details"]["resources"]["room"]) == {
        str(active.id),
        str(archived.id),
    }

    partial = {"reason": "left", "resolutions": [_transfer(active.id, THIRD_USER_ID)]}
    refused = await remove(client, partial)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["details"]["resources"] == {"room": [str(archived.id)]}
    await db.refresh(active)
    assert active.user_id == OTHER_USER_ID

    resolutions = [_transfer(room.id, THIRD_USER_ID) for room in (active, archived)]
    completed = await remove(client, {"reason": "left", "resolutions": resolutions})
    assert completed.status_code == 200, completed.text
    assert set(completed.json()["transferred"]) == {str(active.id), str(archived.id)}
    for room in (active, archived):
        await db.refresh(room)
        assert room.user_id == THIRD_USER_ID
        event = await audit_event(room.id, "ownership.transfer")
        assert event.event_metadata is not None
        assert event.event_metadata["reason"] == "member_exit"
    assert archived.archived_at is not None

    with patch("app.agent_runtime.checkpointer.delete_thread", AsyncMock()):
        await delete_user(db, OTHER_USER_ID)
    await db.commit()
    await db.refresh(deleted)
    assert deleted.deleted_at is not None


async def test_account_erasure_and_foreign_transfer_refused_for_archived_room(
    db: AsyncSession, client: AsyncClient
) -> None:
    await seed_admin(db)
    room = Room(**SCOPE, user_id=OTHER_USER_ID, archived_at=datetime.now(UTC))
    db.add(room)
    await db.commit()
    with pytest.raises(AppError) as blocked:
        await delete_user(db, OTHER_USER_ID)
    assert (blocked.value.status, blocked.value.code) == (409, "resource_transfer_required")
    assert blocked.value.details == {"resources": {"room": [str(room.id)]}}
    refused = await remove(
        client, {"reason": "left", "resolutions": [_transfer(room.id, FOREIGN_USER_ID)]}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["details"] == {"reason": "principal"}
    await db.refresh(room)
    assert room.user_id == OTHER_USER_ID


async def test_governors_transfer_shortcut_respects_current_room_rollout(
    db: AsyncSession, client: AsyncClient, authz: AuthzSwitch
) -> None:
    await seed_admin(db)
    room = Room(**SCOPE, user_id=OTHER_USER_ID, name="Hidden title")
    db.add(room)
    await db.commit()
    service = authz.use(allow(("can_govern", f"room:{room.id}")))

    async def can_transfer_now() -> bool:
        response = await client.get(f"{MEMBERS}/{OTHER_USER_ID}/exit-preview")
        assert response.status_code == 200, response.text
        [item] = response.json()["owned"]
        assert item["resource_id"] == str(room.id) and item["name"] is None
        assert "Hidden title" not in response.text
        return item["can_transfer_now"]

    assert await can_transfer_now() is False
    tenant = await db.get(Tenant, SCOPE["tenant_id"])
    assert tenant is not None
    tenant.settings = {"features": {PROJECTS_ROOMS: True}}
    await db.commit()
    assert await can_transfer_now() is True
    service.enforce_types = frozenset({"room"})
    assert await can_transfer_now() is False


@pytest.mark.usefixtures("room_share_sessions")
async def test_read_only_exit_moves_owned_rooms_and_revokes_held_access(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    authz: AuthzSwitch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_admin(db)
    tenant = await db.get(Tenant, SCOPE["tenant_id"])
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
    leaving = Room(**SCOPE, user_id=OTHER_USER_ID, name="Handoff")
    shared = Room(**SCOPE, user_id=TEST_USER_ID, name="Shared history")
    db.add_all([leaving, shared])
    await seed_confirmed_membership(db, OTHER_USER_ID, leaving)
    await seed_confirmed_membership(db, TEST_USER_ID, shared)
    await db.commit()
    left_obj, shared_obj = f"room:{leaving.id}", f"room:{shared.id}"
    allowed = (
        allow(("can_share", shared_obj), ("can_view", shared_obj), ("can_govern", left_obj))
        | tuples(OTHER_USER_ID, ("can_view", left_obj), ("can_view", shared_obj))
        | tuples(THIRD_USER_ID, ("can_view", left_obj))
    )
    service = authz.use(client=GraphFake(allowed=set(allowed)))
    monkeypatch.setattr("app.authz.runtime._current", service)
    share = await client.post(
        f"{base('room', shared.id)}/grants",
        json={"principal": {"type": "user", "id": str(OTHER_USER_ID)}, "level": "member"},
    )
    assert share.status_code == 201, share.text
    assert share.json()["projection_status"] == "confirmed"
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()
    with acting_as(test_app, OTHER_USER_ID):
        for room in (leaving, shared):
            detail = await client.get(f"/api/rooms/{room.id}")
            assert detail.status_code == 200, detail.text

    ordinary = await client.post(
        f"{base('room', leaving.id)}/transfer", json={"new_owner_id": str(THIRD_USER_ID)}
    )
    assert ordinary.status_code == 403, ordinary.text
    assert ordinary.json()["error"]["code"] == "ROOM_READ_ONLY"
    result = await remove(
        client, {"reason": "left", "resolutions": [_transfer(leaving.id, THIRD_USER_ID)]}
    )
    assert result.status_code == 200, result.text
    assert result.json()["transferred"] == [str(leaving.id)]
    assert result.json()["revoked_grant_ids"] == [share.json()["grant_id"]]
    assert await grants(shared.id, state="active") == []
    periods = await db.execute(
        select(
            RoomMemberPeriod.room_id, RoomMemberPeriod.user_id, RoomMemberPeriod.confirmed_sources
        ).where(
            RoomMemberPeriod.room_id.in_([leaving.id, shared.id]),
            RoomMemberPeriod.ended_at.is_(None),
        )
    )
    assert {(room_id, user_id): sources for room_id, user_id, sources in periods} == {
        (leaving.id, THIRD_USER_ID): {"owner": None},
        (shared.id, TEST_USER_ID): {"owner": None},
    }

    # The injected FGA still allows the previous owner. Current database membership
    # is required on every read, including the views retained during rollback.
    with acting_as(test_app, OTHER_USER_ID):
        for room in (leaving, shared):
            denied = await client.get(f"/api/rooms/{room.id}")
            assert denied.status_code in (403, 404), denied.text
            assert room.name and room.name not in denied.text
    with acting_as(test_app, THIRD_USER_ID):
        detail = await client.get(f"/api/rooms/{leaving.id}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["owner_user_id"] == str(THIRD_USER_ID)
