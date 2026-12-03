"""A caller can repeat room creation after a lost response or an authorization outage."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.client import CheckQuery
from app.authz.outbox import process_outbox
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.tuple_types import RelationTuple
from app.migrations.org_authz_v1.contracts import ORG
from app.models.authz import AuthzOutbox
from app.models.room import Room, RoomMemberPeriod
from tests.authz.d04_support import OwnerStore, Unavailable
from tests.conftest import AuthSession, TestSession, register_session
from tests.rooms.management_api_fixture import ROOMS, member, room_events

__all__ = ["member"]
pytestmark = pytest.mark.usefixtures("room_share_sessions")


async def test_idempotent_creation_is_bound_to_actor_and_never_recreates_a_deleted_room(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    key = str(uuid4())
    rejected = await raw_client.post(
        ROOMS, json={"request_id": "not-a-uuid@example.com"}, headers=member.headers()
    )
    assert rejected.status_code == 422
    first = await raw_client.post(ROOMS, json={"request_id": key}, headers=member.headers())
    assert first.status_code == 201, first.text
    assert first.json()["projection_status"] == "confirmed"
    retry = await raw_client.post(ROOMS, json={"request_id": key}, headers=member.headers())
    assert retry.status_code == 200, retry.text
    assert retry.json()["projection_status"] == "confirmed"
    room_id = first.json()["id"]
    assert retry.json()["id"] == room_id
    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 1
    assert [event.action for event in await room_events(db)] == ["room.create"]

    another = await raw_client.post(
        ROOMS, json={"request_id": str(uuid4())}, headers=member.headers()
    )
    assert another.status_code == 201, another.text
    assert another.json()["id"] != room_id
    outsider = await register_session(raw_client, email="room-retry@example.com", name="Peer")
    own = await raw_client.post(ROOMS, json={"request_id": key}, headers=outsider.headers())
    assert own.status_code == 201, own.text
    assert own.json()["owner_user_id"] == outsider.body["user"]["id"]
    assert own.json()["id"] not in (room_id, another.json()["id"])

    member.apply(raw_client)
    deleted = await raw_client.delete(f"{ROOMS}/{room_id}", headers=member.headers())
    assert deleted.status_code == 204, deleted.text
    hidden = await raw_client.post(ROOMS, json={"request_id": key}, headers=member.headers())
    assert hidden.status_code == 404, hidden.text
    assert await db.scalar(select(func.count()).select_from(Room)) == 3
    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 3
    assert [event.action for event in await room_events(db)] == ["room.create"] * 3 + [
        "room.delete"
    ]


class RoomOwnerStore(OwnerStore):
    """Return can_view only for a room whose org and user tuples are present."""

    allow_views: bool = True

    def _allowed(self, query: CheckQuery) -> bool:
        if query.relation == "can_create_room":
            return query.object == f"organization:{ORG}"
        if not self.allow_views or (f"organization:{ORG}", "org", query.object) not in self.tuples:
            return False
        return (query.user, "owner", query.object) in self.tuples or (
            query.relation == "can_view"
            and any(
                (query.user, role, query.object) in self.tuples for role in ("member", "manager")
            )
        )


@pytest.fixture
async def projection(
    raw_test_app: FastAPI, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> RoomOwnerStore:
    remote = RoomOwnerStore()
    service = AuthzService(remote, mode="enforce")

    async def authorized() -> AuthzService:
        return service

    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, authorized)
    # The signer has already joined their organization. Apply that registration
    # before testing delays introduced specifically by the creation operation.
    landed = await process_outbox(TestSession, remote, authz=service)
    assert not landed.failed
    return remote


def pending_receipt(response: Response, owner: str) -> dict[str, object]:
    assert response.status_code == 202, response.text
    body = response.json()
    assert response.headers["Location"] == f"{ROOMS}/{body['id']}"
    assert response.headers["Retry-After"] == "1"
    assert body == {
        "id": body["id"],
        "owner_user_id": owner,
        "name": None,
        "purpose": None,
        "response_mode": "mention_only",
        "created_at": body["created_at"],
        "updated_at": body["created_at"],
        "last_activity_at": body["created_at"],
        "archived_at": None,
        "permissions": [],
        "projection_status": "pending",
        "location_scope": None,
        "metadata_version": 0,
        "instruction_version": 0,
        "instruction_file_version_ids": [],
        "instructions": None,
        "textCommandsAvailable": False,
    }
    return body


@pytest.mark.parametrize("keyed", [True, False], ids=["idempotency-key", "legacy-empty-body"])
async def test_postcommit_tuple_failure_and_recovery_use_same_room(
    raw_client: AsyncClient,
    db: AsyncSession,
    member: AuthSession,
    projection: RoomOwnerStore,
    keyed: bool,
) -> None:
    owner = member.body["user"]["id"]
    projection.fail_calls = 100
    body = {"request_id": str(uuid4())} if keyed else {}
    initial = await raw_client.post(ROOMS, json=body, headers=member.headers())
    receipt = pending_receipt(initial, owner)
    [room] = (await db.scalars(select(Room))).all()
    assert str(room.id) == receipt["id"]
    assert [event.target_id for event in await room_events(db)] == [str(room.id)]
    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 0
    path = f"{ROOMS}/{room.id}"
    assert (await raw_client.get(path)).status_code == 404
    if keyed:
        # Fixture-only writes stand in for room content after the initial creation.
        room.name = "Private fixture title"
        room.purpose = "Private fixture purpose"
        room.response_mode = "suggest"
        room.last_activity_at = datetime.now(UTC)
        await db.commit()
        pending_again = await raw_client.post(ROOMS, json=body, headers=member.headers())
        assert pending_receipt(pending_again, owner) == receipt

    projection.fail_calls = 0
    # Release the test delivery backoff without advancing the membership clock.
    await db.execute(
        update(AuthzOutbox)
        .where(AuthzOutbox.processed_at.is_(None))
        .values(next_attempt_at=datetime.now(UTC))
    )
    await db.commit()
    drained = await process_outbox(
        TestSession, projection, authz=AuthzService(projection, mode="enforce")
    )
    assert not drained.failed
    assert {
        RelationTuple(f"user:{owner}", "owner", f"room:{room.id}"),
        RelationTuple(f"organization:{ORG}", "org", f"room:{room.id}"),
    } <= projection.stored()
    if keyed:
        recovered = await raw_client.post(ROOMS, json=body, headers=member.headers())
        assert recovered.json()["projection_status"] == "confirmed"
        assert recovered.json()["name"] == "Private fixture title"
    else:
        recovered = await raw_client.get(path)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["id"] == str(room.id)
    assert "can_view" in recovered.json()["permissions"]
    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 1
    assert [event.action for event in await room_events(db)] == ["room.create"]


async def test_no_membership_or_creation_audit_when_creation_check_is_unavailable(
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    db: AsyncSession,
    member: AuthSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable() -> AuthzService:
        return AuthzService(Unavailable(), mode="enforce")

    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, unavailable)
    response = await raw_client.post(
        ROOMS, json={"request_id": str(uuid4())}, headers=member.headers()
    )
    assert response.status_code == 503, response.text
    assert await db.scalar(select(func.count()).select_from(Room)) == 0
    assert await room_events(db) == []


async def test_confirmed_response_needs_the_live_view_verdict_after_tuples_are_written(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, projection: RoomOwnerStore
) -> None:
    projection.allow_views = False
    body = {"request_id": str(uuid4())}
    response = await raw_client.post(ROOMS, json=body, headers=member.headers())
    assert response.status_code == 404, response.text
    [room] = (await db.scalars(select(Room))).all()
    assert str(room.id) not in response.text
    assert len([row for row in projection.stored() if row.object == f"room:{room.id}"]) == 2
    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 0
    assert (await raw_client.get(f"{ROOMS}/{room.id}")).status_code == 404
    repeated = await raw_client.post(ROOMS, json=body, headers=member.headers())
    assert repeated.status_code == 404, repeated.text
    assert await db.scalar(select(func.count()).select_from(Room)) == 1


@pytest.mark.parametrize("keep_access", [True, False], ids=["retains-room-access", "removed"])
async def test_former_owner_cannot_replay_creation_receipt(
    raw_client: AsyncClient,
    db: AsyncSession,
    member: AuthSession,
    projection: RoomOwnerStore,
    keep_access: bool,
) -> None:
    body = {"request_id": str(uuid4())}
    created = await raw_client.post(ROOMS, json=body, headers=member.headers())
    assert created.status_code == 201, created.text
    assert created.json()["projection_status"] == "confirmed"
    assert "can_view" in created.json()["permissions"]
    [room] = (await db.scalars(select(Room))).all()
    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 1
    peer = await register_session(raw_client, email="transfer-peer@example.com", name="Peer")
    member.apply(raw_client)
    transfer = await raw_client.post(
        f"/api/resources/room/{room.id}/transfer",
        json={"new_owner_id": peer.body["user"]["id"], "keep_manager": keep_access},
        headers=member.headers(),
    )
    assert transfer.status_code == 200, transfer.text
    landed = await process_outbox(
        TestSession, projection, authz=AuthzService(projection, mode="enforce")
    )
    assert not landed.failed
    readable = await raw_client.get(f"{ROOMS}/{room.id}")
    assert readable.status_code == (200 if keep_access else 404), readable.text
    if keep_access:
        assert "can_view" in readable.json()["permissions"]
        assert readable.json()["owner_user_id"] == peer.body["user"]["id"]
    stale = await raw_client.post(ROOMS, json=body, headers=member.headers())
    assert stale.status_code == 404, stale.text
    assert str(room.id) not in stale.text and "permissions" not in stale.json()
    assert await db.scalar(select(func.count()).select_from(Room)) == 1
