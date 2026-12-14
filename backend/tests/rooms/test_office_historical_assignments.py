"""Explicit office lookup returns only the caller's current projection for each ID."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.runtime import get_authz
from app.config import settings
from app.feature_settings import ROOM_OFFICE, with_feature
from app.models.organization import Tenant
from app.schemas.room_timeline import RoomTimelineAssignment
from app.services.room_assignment_status_journal import project_room_statuses
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.h01_support import tuples
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.login_fixture import fixture_access
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.office_fixture import enable_office
from tests.rooms.room_execution_fixture import (
    seed_room_execution,
    seed_room_task,
    seed_unit_room_execution,
)
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_office_batch_preserves_input_order_and_applies_fresh_room_scope(
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    first = await seed_unit_room_execution(db, identity_mode="per_user")
    room, owner = first.room, first.actor
    await enable_office(db, owner.tenant_id)
    peer = unit_context(OTHER_USER_ID)
    await add_reader(db, first, peer)
    await admit_room_execution_text(db, first)
    first.assignment.status = "completed"
    await db.flush()
    second = await seed_room_task(
        db, actor=owner, agent=first.agent, room=room, period=first.period, roster=first.roster
    )
    foreign = await seed_room_execution(db, actor=owner, agent=first.agent)
    await admit_room_execution_text(db, second)
    await admit_room_execution_text(db, foreign)
    await db.commit()
    for room_id in (room.id, foreign.room.id):
        await project_room_statuses(db, owner, room_id)
        await db.commit()

    shared = direct_work_authz(
        room, [first.agent], extra=tuples(peer.user_id, ("can_view", f"room:{room.id}"))
    )
    await bind_request_authz(shared)
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: shared)
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(owner.org_id))
    path = f"/api/rooms/{room.id}/office-collaboration"
    missing = uuid4()
    requested = ",".join(
        (
            str(second.assignment.id),
            str(foreign.assignment.id),
            str(missing),
            str(first.assignment.id),
            str(second.assignment.id).upper(),
        )
    )
    for actor in (owner, peer):
        raw_client.cookies.set(settings.cookie_name_access, await fixture_access(actor.user_id))
        response = await raw_client.get(path, params={"assignment_ids": requested})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json().keys() == {"assignments"}
        assert str(missing) not in response.text and str(foreign.assignment.id) not in response.text
        assignments = [
            RoomTimelineAssignment.model_validate(record)
            for record in response.json()["assignments"]
        ]
        assert [(item.id, item.status) for item in assignments] == [
            (second.assignment.id, "running"),
            (first.assignment.id, "completed"),
        ]
        assert all(item.detail_allowed == (actor == owner) for item in assignments)
        absent = await raw_client.get(path, params={"assignment_ids": str(missing)})
        assert absent.status_code == 200 and absent.json() == {"assignments": []}

    unknown_room = await raw_client.get(
        f"/api/rooms/{foreign.room.id}/office-collaboration",
        params={"assignment_ids": str(foreign.assignment.id)},
    )
    assert unknown_room.status_code == 404, unknown_room.text
    assert str(foreign.assignment.id) not in unknown_room.text
    second.assignment.status = "completed"
    await db.flush()
    await project_room_statuses(db, owner, room.id)
    await db.commit()
    changed = await raw_client.get(path, params={"assignment_ids": str(second.assignment.id)})
    assert changed.status_code == 200, changed.text
    [current] = changed.json()["assignments"]
    assert (current["id"], current["status"], current["detailAllowed"]) == (
        str(second.assignment.id),
        "completed",
        False,
    )
    tenant = await db.get_one(Tenant, owner.tenant_id)
    tenant.settings = with_feature(tenant.settings, ROOM_OFFICE, False)
    await db.commit()
    for actor in (peer, owner):
        raw_client.cookies.set(settings.cookie_name_access, await fixture_access(actor.user_id))
        withheld = await raw_client.get(path, params={"assignment_ids": requested})
        assert withheld.status_code == 404 and str(first.assignment.id) not in withheld.text


async def test_office_batch_requires_one_to_fifty_canonical_uuids(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)
    scene = await seed_unit_room_execution(db)
    await enable_office(db, scene.actor.tenant_id)
    raw_client.cookies.set(settings.cookie_name_access, await fixture_access(scene.actor.user_id))
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(scene.actor.org_id))
    path = f"/api/rooms/{scene.room.id}/office-collaboration"
    valid = [str(uuid4()) for _ in range(50)]
    boundary = await raw_client.get(path, params={"assignment_ids": ",".join(valid)})
    assert boundary.status_code == 200 and boundary.json() == {"assignments": []}, boundary.text
    for invalid in (
        "",
        "invalid",
        valid[0].replace("-", ""),
        f"{valid[0]},",
        ",".join([*valid, str(uuid4())]),
    ):
        rejected = await raw_client.get(path, params={"assignment_ids": invalid})
        assert rejected.status_code == 422, (invalid, rejected.text)
    assert (await raw_client.get(path)).status_code == 422
