"""Room share receipts are read-only, scoped to the ACL and bound to one issuance."""

from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.outbox import process_outbox
from app.database import platform_sessions
from app.models.audit_event import AuditEvent
from app.models.authz import AuthzOutbox, AuthzRevocation, ResourceGrant
from app.models.room import Room, RoomMemberPeriod
from tests.authz.d04_support import AuthzSwitch, authz
from tests.authz.e01_support import (
    FOREIGN_USER_ID,
    OTHER_ORG_ID,
    OTHER_USER_ID,
    TEST_ORG_ID,
    TEST_USER_ID,
    THIRD_USER_ID,
    add_member,
    base,
    make_admin,
)
from tests.authz.f03_support import GraphFake
from tests.authz.h01_support import acting_as, tuples
from tests.conftest import TestSession
from tests.rooms.test_room_sharing import _new_room, _permissions, _share, room

__all__ = ["authz", "room"]
pytestmark = pytest.mark.usefixtures("room_share_sessions")


class Receipt(NamedTuple):
    grant_id: str
    granted_at: str

    @classmethod
    def from_response(cls, response: Response) -> "Receipt":
        body = response.json()
        return cls(body["grant_id"], body["granted_at"])

    async def poll(self, client: AsyncClient, room_id: UUID) -> Response:
        return await client.get(
            f"{base('room', room_id)}/grants/{self.grant_id}/projection",
            params={"granted_at": self.granted_at},
        )


async def _projection_rows() -> list[list[tuple[object, ...]]]:
    """Read each row afresh, including journal progress, membership sources and audit payloads."""
    async with TestSession() as db:
        snapshots = []
        for model in (
            Room,
            ResourceGrant,
            RoomMemberPeriod,
            AuthzOutbox,
            AuthzRevocation,
            AuditEvent,
        ):
            rows = await db.execute(select(*model.__table__.c).order_by(model.id))
            snapshots.append([tuple(row) for row in rows])
        return snapshots


@pytest.mark.parametrize("can_view", [True, False])
async def test_polls_observe_worker_result_without_applying_tuples_or_changing_rows(
    room: Room, client: AsyncClient, authz: AuthzSwitch, can_view: bool
) -> None:
    owner_rights = _permissions(room, "can_view", "can_share", "can_revoke")
    authz.use(owner_rights)
    created = await client.post(
        f"{base('room', room.id)}/grants", json=_share("user", OTHER_USER_ID)
    )
    assert created.status_code == 202, created.text
    receipt = Receipt.from_response(created)
    graph = GraphFake(allowed=set(owner_rights))
    if can_view:
        graph.allowed.update(tuples(OTHER_USER_ID, ("can_view", f"room:{room.id}")))
    service = authz.use(client=graph)

    for expected in ("pending", "confirmed" if can_view else "denied"):
        state = await _projection_rows()
        write_calls = list(graph.calls)
        for _ in range(2):
            status = await receipt.poll(client, room.id)
            assert status.status_code == 200, status.text
            assert status.json() == {"grant_id": receipt.grant_id, "projection_status": expected}
        assert await _projection_rows() == state
        assert graph.calls == write_calls

        if expected == "pending":
            run = await process_outbox(
                platform_sessions("authz.outbox_drain", maker=TestSession), graph, authz=service
            )
            assert run.processed


async def test_old_receipt_rejected_after_expiry_edit_role_change_revocation_and_expiration(
    room: Room, client: AsyncClient, db: AsyncSession, authz: AuthzSwitch
) -> None:
    obj = f"room:{room.id}"
    graph = GraphFake(
        allowed=set(
            _permissions(room, "can_view", "can_share", "can_revoke")
            | tuples(OTHER_USER_ID, ("can_view", obj))
            | tuples(THIRD_USER_ID, ("can_view", obj))
        )
    )
    authz.use(client=graph)
    grants = f"{base('room', room.id)}/grants"
    body = _share("user", OTHER_USER_ID)
    initial = await client.post(grants, json=body)
    assert initial.status_code == 201, initial.text
    first = Receipt.from_response(initial)

    expires = datetime.now(UTC) + timedelta(days=1)
    changed = await client.post(grants, json={**body, "expires_at": expires.isoformat()})
    assert changed.status_code == 200, changed.text
    updated = Receipt.from_response(changed)
    assert updated.grant_id == first.grant_id and updated.granted_at != first.granted_at
    assert (await first.poll(client, room.id)).status_code == 404
    assert (await updated.poll(client, room.id)).status_code == 200

    changed = await client.post(grants, json={**body, "level": "editor"})
    assert changed.status_code == 201, changed.text
    editor = Receipt.from_response(changed)
    assert editor.grant_id != updated.grant_id
    assert (await updated.poll(client, room.id)).status_code == 404
    revoked = await client.delete(f"/api/grants/{editor.grant_id}")
    assert revoked.status_code == 204, revoked.text
    assert (await editor.poll(client, room.id)).status_code == 404

    await add_member(db, THIRD_USER_ID)
    expiring = await client.post(grants, json=_share("user", THIRD_USER_ID))
    assert expiring.status_code == 201, expiring.text
    expired = Receipt.from_response(expiring)
    row = await db.get(ResourceGrant, UUID(expired.grant_id))
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    assert (await expired.poll(client, room.id)).status_code == 404


async def test_receipt_cannot_be_polled_under_a_different_room_or_organization(
    room: Room, client: AsyncClient, db: AsyncSession, authz: AuthzSwitch
) -> None:
    other = await _new_room(db, TEST_ORG_ID, TEST_USER_ID)
    foreign = await _new_room(db, OTHER_ORG_ID, FOREIGN_USER_ID)
    graph = GraphFake(
        allowed=set(
            _permissions(room, "can_view", "can_share", "can_revoke")
            | _permissions(other, "can_view", "can_revoke")
            | _permissions(foreign, "can_view", "can_revoke")
            | tuples(OTHER_USER_ID, ("can_view", f"room:{room.id}"))
        )
    )
    authz.use(client=graph)
    shared = await client.post(
        f"{base('room', room.id)}/grants", json=_share("user", OTHER_USER_ID)
    )
    assert shared.status_code == 201, shared.text
    receipt = Receipt.from_response(shared)
    assert (await receipt.poll(client, room.id)).status_code == 200
    for room_id in (other.id, foreign.id, uuid4()):
        response = await receipt.poll(client, room_id)
        assert response.status_code == 404, response.text
    missing = Receipt(str(uuid4()), receipt.granted_at)
    assert (await missing.poll(client, room.id)).status_code == 404


@pytest.mark.parametrize(
    ("role", "status"), [("member", 403), ("outsider", 404), ("manager", 200), ("governor", 200)]
)
async def test_receipt_requires_the_same_current_authority_as_the_grant_list(
    room: Room,
    client: AsyncClient,
    db: AsyncSession,
    authz: AuthzSwitch,
    test_app: FastAPI,
    role: str,
    status: int,
) -> None:
    await add_member(db, THIRD_USER_ID)
    obj = f"room:{room.id}"
    graph = GraphFake(allowed=set(_permissions(room, "can_view", "can_share", "can_revoke")))
    graph.allowed.update(tuples(THIRD_USER_ID, ("can_view", obj)))
    if role in ("member", "manager"):
        graph.allowed.update(tuples(OTHER_USER_ID, ("can_view", obj)))
    if role in ("manager", "governor"):
        graph.allowed.update(tuples(OTHER_USER_ID, ("can_revoke", obj)))
    authz.use(client=graph)
    grants = f"{base('room', room.id)}/grants"
    target = await client.post(grants, json=_share("user", THIRD_USER_ID))
    assert target.status_code == 201, target.text
    receipt = Receipt.from_response(target)

    if role in ("member", "manager"):
        shared = await client.post(grants, json=_share("user", OTHER_USER_ID, role))
        assert shared.status_code == 201, shared.text
    elif role == "governor":
        await make_admin(db, OTHER_USER_ID)
    with acting_as(test_app, OTHER_USER_ID):
        listed = await client.get(grants)
        poll = await receipt.poll(client, room.id)
    assert listed.status_code == poll.status_code == status, (listed.text, poll.text)
    if status == 200:
        assert poll.json() == {"grant_id": receipt.grant_id, "projection_status": "confirmed"}
