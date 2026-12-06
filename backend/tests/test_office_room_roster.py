"""One recipient-scoped room projection supplies the initial office scene."""

from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.client import CheckQuery, Consistency
from app.authz.fake import FakeAuthz
from app.authz.runtime import get_authz
from app.config import settings
from app.feature_settings import PROJECTS_ROOMS, ROOM_OFFICE, with_feature
from app.models.authz import ResourceGrant
from app.models.organization import Tenant
from app.models.room import RoomAgent
from tests.authz.d04_support import OTHER_USER_ID, allow
from tests.authz.h01_support import acting_as, tuples
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.office_fixture import make_office_work
from tests.sqlite_test_engine import engine


async def test_inactive_admission_keeps_only_its_public_membership_record(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_office_work(db, agent_count=2)
    public, hidden = work.agents
    for agent in work.agents:
        agent.archived_at = datetime.now(UTC)
    hidden_member = await db.scalars(
        select(RoomAgent).where(RoomAgent.room_id == work.room.id, RoomAgent.agent_id == hidden.id)
    )
    hidden_member.one().agent_name_snapshot = "model/.moldy-offload/hidden"
    await db.commit()
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    response = await client.get(f"/api/rooms/{work.room.id}/office-roster")
    assert response.status_code == 200, response.text
    assert str(hidden.id) not in response.text
    roster = response.json()
    assert roster["appearances"] == []
    assert all(person["kind"] != "agent" for person in roster["participants"])
    assert roster["agents"] == [
        {"agent_id": str(public.id), "role": "member", "availability": "unavailable"}
    ]


async def test_room_projection_matches_authors_and_only_exposes_visible_appearances(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_office_work(db, agent_count=3)
    room = work.room
    first, second, hidden = work.agents
    saved = {
        "tint": "#7799aa",
        "shape": "chubby",
        "top": "flower",
        "head": "chef",
        "face": "glasses",
        "neck": "bell",
    }  # Older records may lack a slot.
    first.office_appearance, first.office_appearance_version = saved, 8
    hidden.name = "model/.moldy-offload/secret"
    hidden.office_appearance, hidden.office_appearance_version = {**saved, "tint": "#eddefe"}, 5
    room.name = "개발 오피스"
    member = ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="room",
        resource_id=room.id,
        relation="member",
        principal_type="user",
        principal_id=OTHER_USER_ID,
    )
    db.add(member)
    await seed_confirmed_membership(db, OTHER_USER_ID, room)
    await db.commit()

    room_ref = f"room:{room.id}"
    owner = allow(("can_edit", f"agent:{first.id}"), ("can_manage_agents", room_ref))
    viewer = tuples(OTHER_USER_ID, ("can_view", room_ref))
    authz = direct_work_authz(room, work.agents, extra=owner | viewer)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    path = f"/api/rooms/{room.id}"
    for account in (work.actor.user_id, OTHER_USER_ID):
        with acting_as(test_app, account):
            response = await client.get(f"{path}/office-roster")
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "private, no-store"
            assert str(hidden.id) not in response.text and "#eddefe" not in response.text
            projection = response.json()
            assert projection["room_name"] == "개발 오피스"
            assert "can_view" in projection["permissions"]
            same_authors = await client.get(f"{path}/authors")
            assert same_authors.status_code == 200, same_authors.text
            normalized = [
                {key: value for key, value in person.items() if value is not None}
                for person in projection["participants"]
            ]
            assert normalized == same_authors.json()["participants"]
            visible = {str(first.id), str(second.id)}
            agents = {record["agent_id"]: record for record in projection["agents"]}
            assert agents.keys() == visible
            assert all(row["role"] == "member" for row in agents.values())
            outfits = {record["agent_id"]: record for record in projection["appearances"]}
            assert outfits.keys() == visible
            loaded = outfits[str(first.id)]
            assert loaded["version"] == 8 and loaded["can_edit"] == (account == work.actor.user_id)
            assert {k: v for k, v in loaded["appearance"].items() if v is not None} == saved
            assert outfits[str(second.id)] == {
                "agent_id": str(second.id),
                "appearance": None,
                "version": 0,
                "can_edit": False,
            }
            if account == OTHER_USER_ID:
                assert not any(person["canRequest"] for person in normalized)
                assert not any(row["can_edit"] for row in outfits.values())
                assert "can_manage_agents" not in projection["permissions"]

    removed = await client.delete(f"{path}/agents/{first.id}")
    assert removed.status_code == 204, removed.text
    with acting_as(test_app, OTHER_USER_ID):
        refreshed = await client.get(f"{path}/office-roster")
        assert refreshed.status_code == 200, refreshed.text
        assert str(first.id) not in refreshed.text and str(second.id) in refreshed.text
        await db.delete(member)
        await db.commit()
        lost_room = await client.get(f"{path}/office-roster")
        assert lost_room.status_code == 404 and str(second.id) not in lost_room.text


async def test_office_switches_distinguish_history_from_unavailable_office(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_office_work(db)
    agent = work.agents[0]
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit", f"agent:{agent.id}"))
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    room_path = f"/api/rooms/{work.room.id}"
    roster, single = f"{room_path}/office-roster", f"{room_path}/agents/{agent.id}/appearance"
    tenant = await db.get_one(Tenant, work.actor.tenant_id)

    normal = await client.get(roster)
    assert normal.status_code == 200, normal.text
    assert normal.json()["read_only"] is False
    assert normal.json()["appearances"][0]["can_edit"] is True
    for archive in (True, False):
        work.room.archived_at = datetime.now(UTC) if archive else None
        tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, archive)
        await db.commit()
        history = await client.get(roster)
        assert history.status_code == 200, history.text
        assert history.json()["read_only"] is True
        assert history.json()["appearances"][0]["can_edit"] is False
        assert (await client.get(single)).json()["can_edit"] is False

    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
    tenant.settings = with_feature(tenant.settings, ROOM_OFFICE, False)
    await db.commit()
    for path in (roster, single):
        denied = await client.get(path)
        assert denied.status_code == 404, denied.text
        assert str(agent.id) not in denied.text
    assert (await client.get(f"{room_path}/authors")).status_code == 200
    assert (await client.get(room_path)).status_code == 200

    tenant.settings = with_feature(tenant.settings, ROOM_OFFICE, True)
    await db.commit()
    with monkeypatch.context() as office_stop:
        office_stop.setattr(settings, "projects_rooms_office_enabled", False)
        for path in (roster, single):
            stopped = await client.get(path)
            assert stopped.status_code == 404, stopped.text
        assert (await client.get(f"{room_path}/authors")).status_code == 200
        assert (await client.get(room_path)).status_code == 200
    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    for path in (roster, single, room_path):
        stopped = await client.get(path)
        assert stopped.status_code == 404, stopped.text


async def test_seven_employees_do_not_multiply_queries_or_edit_checks(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = await make_office_work(db)
    large = await make_office_work(db, agent_count=7)
    checks: list[int] = []
    batch_check = FakeAuthz.batch_check

    async def count_batch(
        source: FakeAuthz, queries: Sequence[CheckQuery], *, consistency: Consistency
    ) -> tuple[bool, ...]:
        edited_agents = [
            q for q in queries if q.relation == "can_edit" and q.object.startswith("agent:")
        ]
        if edited_agents:
            checks.append(len(edited_agents))
        return await batch_check(source, queries, consistency=consistency)

    monkeypatch.setattr(FakeAuthz, "batch_check", count_batch)

    async def query_counts(work: DirectWork) -> tuple[int, int]:
        authz = direct_work_authz(
            work.room,
            work.agents,
            extra=allow(*[("can_edit", f"agent:{a.id}") for a in work.agents]),
        )
        monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
        statements: list[str] = []

        def count_select(statement: str, **_kwargs: object) -> None:
            if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                statements.append(statement)

        checks.clear()
        event.listen(engine.sync_engine, "before_cursor_execute", count_select, named=True)
        try:
            loaded = await client.get(f"/api/rooms/{work.room.id}/office-roster")
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", count_select)
        assert loaded.status_code == 200, loaded.text
        assert len(loaded.json()["appearances"]) == len(work.agents)
        assert statements and all(a["can_edit"] for a in loaded.json()["appearances"])
        assert checks and set(checks) == {len(work.agents)}
        return len(statements), len(checks)

    assert await query_counts(small) == await query_counts(large)
