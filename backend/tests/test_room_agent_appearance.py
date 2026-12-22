"""The office edits one shared outfit per visible room agent through the Rooms API."""

import asyncio
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import get_authz
from app.migrations.org_authz_v1.contracts import ORG, TENANT
from app.models.authz import ResourceGrant
from app.services.tenants.versioning import etag
from tests.authz.d04_support import OTHER_USER_ID, allow
from tests.authz.h01_support import acting_as, tuples
from tests.conftest import AuthSession, make_agent, make_model
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.management_api_fixture import ROOMS, member
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.office_fixture import enable_office, make_office_work
from tests.sqlite_test_engine import concurrent_sqlite_sessions

__all__ = ["concurrent_sqlite_sessions", "member"]

OUTFIT = {
    "tint": "#197da4",
    "shape": "chubby",
    "top": "antenna",
    "head": "mailcap",
    "face": "monocle",
    "neck": "bell",
    "hand": "leaf-coaster",
}
SECOND_OUTFIT = {
    "tint": "#ffaf85",
    "shape": "mini",
    "top": "flower",
    "head": "beret",
    "face": "heart",
    "neck": "bowtie",
    "hand": "pea-pod-cushion",
}


def appearance_path(room_id: UUID | str, agent_id: UUID) -> str:
    return f"{ROOMS}/{room_id}/agents/{agent_id}/appearance"


async def test_shared_outfit_survives_reopen_conflicts_and_a_versioned_reset(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    await enable_office(db, TENANT)
    owner = UUID(member.body["user"]["id"])
    model = await make_model(db)
    first, second = [
        await make_agent(db, model_id=model.id, user_id=owner, tenant_id=TENANT, org_id=ORG)
        for _ in range(2)
    ]
    await db.commit()
    room_ids: list[str] = []
    for agents in ((first, second), (first,)):
        room = await raw_client.post(ROOMS, json={}, headers=member.headers())
        assert room.status_code == 201, room.text
        room_id = room.json()["id"]
        room_ids.append(room_id)
        for agent in agents:
            invite = await raw_client.post(
                f"{ROOMS}/{room_id}/agents",
                json={"agent_id": str(agent.id), "role": "member"},
                headers=member.headers(),
            )
            assert invite.status_code == 201, invite.text

    stamps = {agent.id: etag(agent.updated_at) for agent in (first, second)}
    first_path = appearance_path(room_ids[0], first.id)
    second_path = appearance_path(room_ids[0], second.id)
    another_room = appearance_path(room_ids[1], first.id)
    for path, agent in ((first_path, first), (second_path, second), (another_room, first)):
        initial = await raw_client.get(path)
        assert initial.status_code == 200, initial.text
        assert initial.headers["cache-control"] == "private, no-store"
        assert initial.json() == {
            "agent_id": str(agent.id),
            "version": 0,
            "can_edit": True,
            "appearance": None,
            "image_etag": stamps[agent.id],
        }

    first_save = {"expected_version": 0, "appearance": OUTFIT}
    assert (await raw_client.put(first_path, json=first_save)).status_code == 403
    for path, agent, outfit in ((first_path, first, OUTFIT), (second_path, second, SECOND_OUTFIT)):
        saved = await raw_client.put(
            path, json={"expected_version": 0, "appearance": outfit}, headers=member.headers()
        )
        assert saved.status_code == 200, saved.text
        assert saved.headers["cache-control"] == "private, no-store"
        assert saved.json() == {
            "agent_id": str(agent.id),
            "can_edit": True,
            "appearance": outfit,
            "version": 1,
            "image_etag": stamps[agent.id],
        }
        assert (await raw_client.get(path)).json() == saved.json()
    assert (await raw_client.get(another_room)).json() == (await raw_client.get(first_path)).json()

    for appearance in (SECOND_OUTFIT, OUTFIT, None):
        stale = await raw_client.put(
            another_room,
            json={"expected_version": 0, "appearance": appearance},
            headers=member.headers(),
        )
        assert stale.status_code == 409, stale.text
    latest = (await raw_client.get(another_room)).json()
    assert latest["appearance"] == OUTFIT and latest["version"] == 1

    reset = await raw_client.put(
        another_room,
        json={"expected_version": latest["version"], "appearance": None},
        headers=member.headers(),
    )
    assert reset.status_code == 200, reset.text
    assert reset.json() == {**latest, "appearance": None, "version": 2}
    assert (await raw_client.get(first_path)).json() == reset.json()
    old_save = await raw_client.put(first_path, json=first_save, headers=member.headers())
    assert old_save.status_code == 409
    assert (await raw_client.get(second_path)).json()["appearance"] == SECOND_OUTFIT

    never_invited = appearance_path(room_ids[1], second.id)
    assert (await raw_client.get(never_invited)).status_code == 404
    denied = await raw_client.put(never_invited, json=first_save, headers=member.headers())
    assert denied.status_code == 404
    removed = await raw_client.delete(
        first_path.removesuffix("/appearance"), headers=member.headers()
    )
    assert removed.status_code == 204, removed.text
    assert (await raw_client.get(first_path)).status_code == 404
    assert (await raw_client.get(another_room)).json() == reset.json()


async def test_room_viewer_can_read_an_outfit_but_loses_edit_access_on_revocation(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_office_work(db)
    room = work.room
    agent = work.agents[0]
    room_ref, agent_ref = f"room:{room.id}", f"agent:{agent.id}"
    member_grant = ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="room",
        resource_id=room.id,
        relation="member",
        principal_type="user",
        principal_id=OTHER_USER_ID,
    )
    edit_grant = ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="agent",
        resource_id=agent.id,
        relation="editor",
        principal_type="user",
        principal_id=OTHER_USER_ID,
    )
    db.add_all([member_grant, edit_grant])
    await seed_confirmed_membership(db, OTHER_USER_ID, room)
    await db.commit()

    viewer = tuples(OTHER_USER_ID, ("can_view", room_ref))
    editor = tuples(OTHER_USER_ID, ("can_run", agent_ref), ("can_edit", agent_ref))
    owner = allow(("can_edit", agent_ref))
    authz = direct_work_authz(room, work.agents, extra=viewer | editor | owner)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    path = appearance_path(room.id, agent.id)
    with acting_as(test_app, OTHER_USER_ID):
        assert (await client.get(path)).json()["can_edit"] is True
        saved = await client.put(path, json={"expected_version": 0, "appearance": OUTFIT})
        assert saved.status_code == 200, saved.text

        await db.delete(edit_grant)
        await db.commit()
        authz = direct_work_authz(room, work.agents, extra=viewer | owner)
        visible = await client.get(path)
        assert visible.status_code == 200, visible.text
        assert "image_etag" in saved.json()
        assert visible.json() == {
            **{key: value for key, value in saved.json().items() if key != "image_etag"},
            "can_edit": False,
        }
        for version in (0, 1):
            denied = await client.put(path, json={"expected_version": version, "appearance": None})
            assert denied.status_code == 403, denied.text

        await db.delete(member_grant)
        await db.commit()
        assert (await client.get(path)).status_code == 404
        hidden = await client.put(path, json={"expected_version": 1, "appearance": None})
        assert hidden.status_code == 404, hidden.text
    assert (await client.get(path)).json() == saved.json()


async def test_simultaneous_first_saves_only_accept_one_outfit(
    concurrent_sqlite_sessions: None,
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = await make_office_work(db)
    agent = work.agents[0]
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit", f"agent:{agent.id}"))
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    path = appearance_path(work.room.id, agent.id)
    first, second = await asyncio.gather(
        client.put(path, json={"expected_version": 0, "appearance": OUTFIT}),
        client.put(path, json={"expected_version": 0, "appearance": SECOND_OUTFIT}),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409], [first.text, second.text]
    winner = first if first.status_code == 200 else second
    assert winner.json()["version"] == 1
    assert winner.json()["appearance"] == (OUTFIT if first is winner else SECOND_OUTFIT)
    assert (await client.get(path)).json() == winner.json()


@pytest.mark.parametrize("old_hand", ["retired-maraca", None], ids=["retired", "missing"])
async def test_legacy_slot_preserves_the_other_choices_and_can_be_reset(
    old_hand: str | None,
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = await make_office_work(db)
    agent = work.agents[0]
    saved = {key: value for key, value in OUTFIT.items() if key != "hand"}
    if old_hand is not None:
        saved["hand"] = old_hand
    agent.office_appearance = saved
    agent.office_appearance_version = 4
    await db.commit()
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit", f"agent:{agent.id}"))
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    path = appearance_path(work.room.id, agent.id)
    read = await client.get(path)
    assert read.status_code == 200, read.text
    current = read.json()
    assert current["version"] == 4 and current["can_edit"] is True
    appearance = current["appearance"]
    assert appearance.get("hand") == old_hand
    assert {key: value for key, value in appearance.items() if key != "hand"} == {
        key: value for key, value in OUTFIT.items() if key != "hand"
    }
    reset = await client.put(
        path, json={"expected_version": current["version"], "appearance": None}
    )
    assert reset.status_code == 200, reset.text
    assert reset.json() == {**current, "appearance": None, "version": 5}
    assert (await client.get(path)).json() == reset.json()


async def test_invalid_appearance_and_preview_fields_leave_the_version_untouched(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_office_work(db)
    agent = work.agents[0]
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit", f"agent:{agent.id}"))
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    path = appearance_path(work.room.id, agent.id)
    invalid_outfits = [
        {**OUTFIT, **patch}
        for patch in (
            {"tint": "#123"},
            {"tint": "197da4"},
            {"shape": "giant"},
            {"head": "mug"},
            {"face": "book"},
            {"top": "bell"},
            {"neck": "antenna"},
            {"hand": "beanie"},
            {"expression": "wink"},
        )
    ]
    invalid_outfits.append({key: value for key, value in OUTFIT.items() if key != "hand"})
    payloads: list[dict[str, object]] = [
        {"expected_version": 0, "appearance": outfit} for outfit in invalid_outfits
    ]
    payloads.extend(
        (
            {"expected_version": 0},
            {"appearance": None},
            {"expected_version": -1, "appearance": None},
            {"expected_version": True, "appearance": None},
            {"expected_version": 0, "appearance": None, "can_edit": True},
        )
    )
    for payload in payloads:
        invalid = await client.put(path, json=payload)
        assert invalid.status_code == 422, (payload, invalid.text)
    current = await client.get(path)
    assert current.status_code == 200, current.text
    assert current.json()["version"] == 0 and current.json()["appearance"] is None


async def _set_feature(db: AsyncSession, tenant_id: UUID, key: str, value: bool) -> None:
    from app.feature_settings import with_feature
    from app.models.organization import Tenant

    tenant = await db.get_one(Tenant, tenant_id)
    tenant.settings = with_feature(tenant.settings, key, value)
    await db.commit()


async def test_agent_route_and_room_route_share_one_outfit_version(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.feature_settings import ROOM_OFFICE

    work = await make_office_work(db)
    agent = work.agents[0]
    stamp = etag(agent.updated_at)
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit", f"agent:{agent.id}"))
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    agent_path = f"/api/agents/{agent.id}/appearance"
    room_path = appearance_path(work.room.id, agent.id)

    first = await client.get(agent_path)
    assert first.status_code == 200, first.text
    assert first.headers["cache-control"] == "private, no-store"
    assert first.json() == {
        "agent_id": str(agent.id),
        "version": 0,
        "appearance": None,
        "can_edit": True,
        "image_etag": stamp,
    }
    saved = await client.put(agent_path, json={"expected_version": 0, "appearance": OUTFIT})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {**first.json(), "version": 1, "appearance": OUTFIT}
    assert (await client.get(room_path)).json() == saved.json()
    stale_room = await client.put(room_path, json={"expected_version": 0, "appearance": None})
    assert stale_room.status_code == 409
    from_room = await client.put(
        room_path, json={"expected_version": 1, "appearance": SECOND_OUTFIT}
    )
    assert from_room.status_code == 200, from_room.text
    assert (await client.get(agent_path)).json() == from_room.json()
    stale_agent = await client.put(agent_path, json={"expected_version": 1, "appearance": None})
    assert stale_agent.status_code == 409
    assert stale_agent.json()["error"]["code"] == "OFFICE_APPEARANCE_CONFLICT"

    await _set_feature(db, work.actor.tenant_id, ROOM_OFFICE, False)
    assert (await client.get(room_path)).status_code == 404
    reset = await client.put(agent_path, json={"expected_version": 2, "appearance": None})
    assert reset.status_code == 200, reset.text
    assert reset.json() == {**from_room.json(), "version": 3, "appearance": None}
    await db.refresh(agent)
    assert etag(agent.updated_at) == stamp


async def test_upload_from_a_room_rechecks_the_room_and_plain_uploads_do_not(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    from datetime import UTC, datetime

    from app.config import settings
    from app.feature_settings import PROJECTS_ROOMS, ROOM_OFFICE
    from tests.agent_avatar_support import upload_image

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    work = await make_office_work(db)
    room, agent = work.room, work.agents[0]
    member_grant = ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="room",
        resource_id=room.id,
        relation="member",
        principal_type="user",
        principal_id=OTHER_USER_ID,
    )
    db.add(member_grant)
    await seed_confirmed_membership(db, OTHER_USER_ID, room)
    await db.commit()
    room_ref, agent_ref = f"room:{room.id}", f"agent:{agent.id}"
    other = tuples(OTHER_USER_ID, ("can_view", room_ref), ("can_run", agent_ref))
    other |= tuples(OTHER_USER_ID, ("can_edit", agent_ref))
    authz = direct_work_authz(room, work.agents, extra=other | allow(("can_edit", agent_ref)))
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    source = str(room.id)

    async def current() -> str:
        response = await client.get(f"/api/agents/{agent.id}/appearance")
        assert response.status_code == 200, response.text
        return response.json()["image_etag"]

    def renders() -> int:
        return len(list((tmp_path / str(agent.id)).glob("render-*.png")))

    with acting_as(test_app, OTHER_USER_ID):
        accepted = await upload_image(client, agent.id, await current(), 0, source_room_id=source)
        assert accepted.status_code == 200, accepted.text
        await db.delete(member_grant)
        await db.commit()
        left = await upload_image(client, agent.id, await current(), 0, source_room_id=source)
        assert left.status_code == 404, left.text
    assert renders() == 1

    await _set_feature(db, work.actor.tenant_id, PROJECTS_ROOMS, False)
    read_only = await upload_image(client, agent.id, await current(), 0, source_room_id=source)
    assert read_only.status_code == 403
    assert read_only.json()["error"]["code"] == "ROOM_READ_ONLY"
    await _set_feature(db, work.actor.tenant_id, PROJECTS_ROOMS, True)

    room.archived_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    archived = await upload_image(client, agent.id, await current(), 0, source_room_id=source)
    assert archived.status_code == 409
    assert archived.json()["error"]["code"] == "ROOM_ARCHIVED"

    await _set_feature(db, work.actor.tenant_id, ROOM_OFFICE, False)
    office_off = await upload_image(client, agent.id, await current(), 0, source_room_id=source)
    assert office_off.status_code == 404
    assert renders() == 1
    plain = await upload_image(client, agent.id, await current(), 0)
    assert plain.status_code == 200, plain.text
    assert renders() == 2
