"""A caller can repeat room creation after a lost response or an authorization outage."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.fake import FakeAuthz, FakeTupleStore
from app.authz.outbox import OutboxRun, process_outbox
from app.authz.resource_lifecycle import LifecycleChange, apply_lifecycle
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.tuple_types import RelationTuple
from app.migrations.org_authz_v1.contracts import ORG
from app.models.authz import AuthzOutbox
from app.models.room import Room, RoomMemberPeriod
from app.services import rooms
from tests.conftest import AuthSession, TestSession, register_session
from tests.rooms.management_api_fixture import ROOMS, member, room_events

__all__ = ["member"]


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
    retry = await raw_client.post(ROOMS, json={"request_id": key}, headers=member.headers())
    assert retry.status_code == 200, retry.text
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


@pytest.mark.parametrize("keyed", [True, False], ids=["idempotency-key", "legacy-empty-body"])
async def test_postcommit_tuple_failure_and_recovery_use_same_room(
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    db: AsyncSession,
    member: AuthSession,
    monkeypatch: pytest.MonkeyPatch,
    keyed: bool,
) -> None:
    actor = f"user:{member.body['user']['id']}"
    allowed = frozenset({(actor, "can_create_room", f"organization:{ORG}")})
    writer = FakeTupleStore(fail_calls=2)

    async def apply_to_test_store(change: LifecycleChange, authz: AuthzService) -> OutboxRun:
        return await apply_lifecycle(change, authz, writer=writer, sessions=TestSession)

    async def authorized() -> AuthzService:
        return AuthzService(FakeAuthz(allowed), mode="enforce")

    monkeypatch.setattr(rooms, "apply_lifecycle", apply_to_test_store)
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, authorized)
    body = {"request_id": str(uuid4())} if keyed else {}
    initial = await raw_client.post(ROOMS, json=body, headers=member.headers())
    if keyed:
        assert initial.status_code == 503, initial.text
    else:
        assert initial.status_code == 201, initial.text
        assert initial.json()["permissions"] == []
        assert initial.json()["name"] is None and initial.json()["purpose"] is None
    [room] = (await db.scalars(select(Room))).all()
    assert [event.target_id for event in await room_events(db)] == [str(room.id)]
    obj = f"room:{room.id}"

    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 0
    writer.fail_calls = 0
    allowed = allowed | {(actor, "can_view", obj)}
    # Make the failed delivery due now so the confirmed membership and the
    # subsequent HTTP request share the same clock.
    await db.execute(
        update(AuthzOutbox)
        .where(AuthzOutbox.processed_at.is_(None))
        .values(next_attempt_at=datetime.now(UTC))
    )
    await db.commit()
    drained = await process_outbox(TestSession, writer, authz=await authorized())
    assert not drained.failed
    assert {
        RelationTuple(actor, "owner", obj),
        RelationTuple(f"organization:{ORG}", "org", obj),
    } <= writer.stored()
    if keyed:
        recovered = await raw_client.post(ROOMS, json=body, headers=member.headers())
    else:
        assert initial.json()["id"] == str(room.id)
        recovered = await raw_client.get(f"{ROOMS}/{room.id}")
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["id"] == str(room.id)
    assert await db.scalar(select(func.count()).select_from(RoomMemberPeriod)) == 1
    assert [event.action for event in await room_events(db)] == ["room.create"]
