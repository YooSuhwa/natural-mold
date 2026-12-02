"""Grant receipts when the recipient's post-commit permission check cannot confirm access."""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.authz.client import AuthzUnavailable, CheckQuery
from app.authz.outbox import process_outbox
from app.database import platform_sessions
from app.models.room import Room
from tests.authz.d04_support import OTHER_USER_ID, AuthzSwitch, allow, authz
from tests.authz.e01_support import base, grants
from tests.authz.f03_support import GraphFake
from tests.authz.h01_support import acting_as, tuples
from tests.conftest import TestSession
from tests.rooms.member_period_fixture import periods
from tests.rooms.test_room_sharing import room

__all__ = ["authz", "room"]

pytestmark = pytest.mark.usefixtures("room_share_sessions")


class RecipientOutage(GraphFake):
    recipient_unavailable = True

    def _ok(self, query: CheckQuery) -> bool:
        if self.recipient_unavailable and query.user == f"user:{OTHER_USER_ID}":
            raise AuthzUnavailable("check")
        return super()._ok(query)


async def test_post_commit_recipient_outage_acknowledges_the_same_grant_after_recovery(
    client: AsyncClient,
    room: Room,
    authz: AuthzSwitch,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.authz.room_membership_drain._RETRY_DELAY", timedelta(microseconds=1))
    obj = f"room:{room.id}"
    graph = RecipientOutage(
        allowed=set(
            allow(("can_view", obj), ("can_share", obj)) | tuples(OTHER_USER_ID, ("can_view", obj))
        )
    )
    service = authz.use(client=graph)
    url = f"{base('room', room.id)}/grants"
    body = {"principal": {"type": "user", "id": str(OTHER_USER_ID)}, "level": "member"}

    pending = await client.post(url, json=body)
    assert pending.status_code == 202, pending.text
    receipt = pending.json()
    assert receipt["projection_status"] == "pending"
    [grant] = await grants(room.id)
    assert str(grant.id) == receipt["grant_id"]
    assert (f"user:{OTHER_USER_ID}", "member", obj) in graph.tuples
    assert await periods(room, OTHER_USER_ID) == []
    with acting_as(test_app, OTHER_USER_ID):
        first_read = await client.get(f"/api/rooms/{room.id}")
    assert first_read.status_code == 404, first_read.text
    retry = await client.post(url, json=body)
    assert retry.status_code == 202, retry.text
    assert retry.json() == receipt

    graph.recipient_unavailable = False
    await process_outbox(
        platform_sessions("authz.outbox_drain", maker=TestSession), graph, authz=service
    )
    with acting_as(test_app, OTHER_USER_ID):
        recovered = await client.get(f"/api/rooms/{room.id}")
    assert recovered.status_code == 200, recovered.text
    confirmed = await client.post(url, json=body)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == {**receipt, "projection_status": "confirmed"}
    assert [saved.id for saved in await grants(room.id)] == [grant.id]


async def test_clean_post_commit_recipient_denial_returns_conflict_without_room_access(
    client: AsyncClient, room: Room, authz: AuthzSwitch, test_app: FastAPI
) -> None:
    obj = f"room:{room.id}"
    graph = GraphFake(allowed=set(allow(("can_view", obj), ("can_share", obj))))
    authz.use(client=graph)
    url = f"{base('room', room.id)}/grants"
    body = {"principal": {"type": "user", "id": str(OTHER_USER_ID)}, "level": "member"}
    for _ in range(2):
        denied = await client.post(url, json=body)
        assert denied.status_code == 409, denied.text
        assert denied.json()["error"]["code"] == "ROOM_GRANT_PROJECTION_DENIED"
    [saved] = await grants(room.id)
    assert saved.principal_id == OTHER_USER_ID
    assert (f"user:{OTHER_USER_ID}", "member", obj) in graph.tuples
    assert await periods(room, OTHER_USER_ID) == []
    with acting_as(test_app, OTHER_USER_ID):
        denied_read = await client.get(f"/api/rooms/{room.id}")
    assert denied_read.status_code == 404, denied_read.text
