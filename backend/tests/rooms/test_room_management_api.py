"""Room management through the ordinary cookie-authenticated product API."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.migrations.org_authz_v1.contracts import ORG, TENANT
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from app.services import rooms_participants
from tests.conftest import AuthSession, make_agent, make_model, register_session
from tests.rooms.management_api_fixture import ROOMS, member, room_events

__all__ = ["member"]


async def create_room(client: AsyncClient, member: AuthSession) -> str:
    result = await client.post(ROOMS, json={}, headers=member.headers())
    assert result.status_code == 201, result.text
    detail = result.json()
    assert detail["projection_status"] == "confirmed"
    assert detail["owner_user_id"] == member.body["user"]["id"]
    assert detail["name"] is None and detail["purpose"] is None
    assert detail["response_mode"] == "mention_only"
    assert detail["archived_at"] is None
    assert {"can_view", "can_edit_room", "can_archive", "can_delete"} <= set(detail["permissions"])
    return detail["id"]


async def test_create_requires_csrf_and_rejects_user_text_before_persistence(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    missing_token = await raw_client.post(ROOMS, json={})
    assert missing_token.status_code == 403

    for field in ("name", "purpose"):
        result = await raw_client.post(
            ROOMS, json={field: "unadmitted-content@example.com"}, headers=member.headers()
        )
        assert result.status_code == 422, result.text
    assert await db.scalar(select(func.count()).select_from(Room)) == 0
    assert await room_events(db) == []

    room_id = await create_room(raw_client, member)
    path = f"{ROOMS}/{room_id}"
    for payload in (
        {"response_mode": "suggest", "name": "unadmitted-content@example.com"},
        {"purpose": "unadmitted-content@example.com"},
        {"response_mode": "unadmitted-content@example.com"},
    ):
        result = await raw_client.patch(path, json=payload, headers=member.headers())
        assert result.status_code == 422, result.text
    room = await db.get(Room, UUID(room_id))
    assert room is not None and room.name is None and room.purpose is None
    assert room.response_mode == "mention_only"
    assert [event.action for event in await room_events(db)] == ["room.create"]


async def test_lifecycle_is_read_only_while_archived_and_records_one_body_free_event_per_change(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room_id = await create_room(raw_client, member)
    actor_id = UUID(member.body["user"]["id"])
    path = f"{ROOMS}/{room_id}"
    headers = {**member.headers(), "User-Agent": "test-agent@example.com"}
    updated = await raw_client.patch(path, json={"response_mode": "suggest"}, headers=headers)
    assert updated.status_code == 200, updated.text
    assert updated.json()["response_mode"] == "suggest"

    archived = await raw_client.post(f"{path}/archive", headers=headers)
    assert archived.status_code == 200, archived.text
    archived_at = archived.json()["archived_at"]
    assert archived_at and archived.json() == {"id": room_id, "archived_at": archived_at}
    repeated = await raw_client.post(f"{path}/archive", headers=headers)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == archived.json()
    detail = await raw_client.get(path)
    assert detail.status_code == 200, detail.text
    assert detail.json()["archived_at"] == archived_at
    active = await raw_client.get(ROOMS)
    assert active.json()["items"] == []
    archived_list = await raw_client.get(ROOMS, params={"archived": "true"})
    assert [room["id"] for room in archived_list.json()["items"]] == [room_id]
    read_only = await raw_client.patch(
        path, json={"response_mode": "mention_only"}, headers=headers
    )
    assert read_only.status_code == 409, read_only.text
    for _ in range(2):
        restored = await raw_client.post(f"{path}/restore", headers=headers)
        assert restored.status_code == 200, restored.text
        assert restored.json() == {"id": room_id, "archived_at": None}

    period = await db.scalar(
        select(RoomMemberPeriod).where(RoomMemberPeriod.room_id == UUID(room_id))
    )
    assert period is not None and period.ended_at is None
    deleted = await raw_client.delete(path, headers=headers)
    assert deleted.status_code == 204, deleted.text
    assert deleted.content == b""
    assert (await raw_client.get(path)).status_code == 404
    assert (await raw_client.post(f"{path}/restore", headers=headers)).status_code == 404
    for archived_filter in ("true", "false"):
        result = await raw_client.get(
            ROOMS, params={"archived": archived_filter, "include_room_id": room_id}
        )
        assert result.json() == {"items": [], "has_more": False, "pinned": None}
    room = await db.get(Room, UUID(room_id))
    assert room is not None and room.deleted_at is not None
    assert room.response_mode == "suggest"
    await db.refresh(period)
    assert period.ended_at is not None

    events = await room_events(db)
    assert [event.action for event in events] == [
        "room.create",
        "room.update",
        "room.archive",
        "room.restore",
        "room.delete",
    ]
    for event in events:
        assert event.actor_type == "user" and event.actor_user_id == actor_id
        assert event.owner_user_id == actor_id and event.target_id == room_id
        assert event.tenant_id == TENANT and event.org_id == ORG
        assert event.outcome == "success"
        assert event.actor_email_snapshot is None and event.owner_email_snapshot is None
        assert event.target_name_snapshot is None and event.user_agent is None
        assert event.reason_message is None and event.ip_address is None
        assert event.event_metadata == (
            {"response_mode": "suggest"} if event.action == "room.update" else None
        )


async def test_visible_page_search_offset_and_pinned_room_use_authorized_order(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = UUID(member.body["user"]["id"])
    now = datetime.now(UTC)
    # Only trusted seed data can set the search terms at the management stage.
    rooms = [
        Room(
            tenant_id=TENANT,
            org_id=ORG,
            user_id=owner,
            name=name,
            last_activity_at=now - timedelta(minutes=i),
        )
        for i, name in enumerate(("Finance June", "Roadmap", "Finance May", "Finance April"))
    ]
    db.add_all(rooms)
    await db.commit()
    ids = [str(room.id) for room in rooms]
    recent = await raw_client.get(ROOMS, params={"limit": 2, "include_room_id": ids[3]})
    assert recent.status_code == 200, recent.text
    assert [room["id"] for room in recent.json()["items"]] == ids[:2]
    assert recent.json()["has_more"] is True and recent.json()["pinned"]["id"] == ids[3]
    search = await raw_client.get(ROOMS, params={"limit": 2, "offset": 1, "search": "finAnCE"})
    assert search.status_code == 200, search.text
    assert [room["id"] for room in search.json()["items"]] == ids[2:]
    assert search.json()["has_more"] is False and search.json()["pinned"] is None

    outsider = await register_session(raw_client, email="rooms-other@example.com", name="Member")
    assert outsider.body["user"]["id"] != member.body["user"]["id"]
    hidden = await raw_client.get(ROOMS, params={"search": "Finance", "include_room_id": ids[3]})
    assert hidden.json() == {"items": [], "has_more": False, "pinned": None}
    assert (await raw_client.get(f"{ROOMS}/{ids[3]}")).status_code == 404
    assert (await raw_client.get(f"{ROOMS}/{ids[3]}/governance")).status_code == 404
    invite = AsyncMock(side_effect=AssertionError("Unauthorized agent lookup"))
    monkeypatch.setattr(rooms_participants, "invite_agent", invite)
    agent = str(uuid4())
    for room_id in (ids[3], str(uuid4())):
        path = f"{ROOMS}/{room_id}/agents"
        denied = await raw_client.post(
            path, json={"agent_id": agent, "role": "member"}, headers=outsider.headers()
        )
        assert denied.status_code == 404, denied.text
        assert denied.json()["error"]["code"] == "ROOM_NOT_FOUND"
    invite.assert_not_awaited()
    assert await room_events(db) == []


async def test_feature_off_preserves_read_access_to_existing_rooms_and_blocks_new_writes(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room_id = await create_room(raw_client, member)
    path = f"{ROOMS}/{room_id}"
    tenant = await db.get(Tenant, TENANT)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()

    listed = await raw_client.get(ROOMS, params={"include_room_id": room_id})
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [room_id]
    assert listed.json()["pinned"]["id"] == room_id
    detail = await raw_client.get(path)
    assert detail.status_code == 200, detail.text
    assert detail.json()["permissions"] == ["can_view"]
    roster = await raw_client.get(f"{path}/participants")
    assert roster.status_code == 200, roster.text
    assert [person["user_id"] for person in roster.json()["humans"]] == [member.body["user"]["id"]]

    headers = member.headers()
    for result in (
        await raw_client.get(f"{path}/agent-candidates"),
        await raw_client.delete(path, headers=headers),
        await raw_client.post(ROOMS, json={}, headers=headers),
        await raw_client.patch(path, json={"response_mode": "suggest"}, headers=headers),
        await raw_client.post(f"{path}/archive", headers=headers),
        await raw_client.post(f"{path}/restore", headers=headers),
        await raw_client.post(
            f"{path}/agents", json={"agent_id": str(uuid4()), "role": "writer"}, headers=headers
        ),
    ):
        assert result.status_code == 403, result.text
        assert result.json()["error"]["code"] == "ROOM_READ_ONLY"

    outsider = await register_session(raw_client, email="feature-off-peer@example.com", name="Peer")
    hidden = await raw_client.get(ROOMS, params={"include_room_id": room_id})
    assert hidden.status_code == 200, hidden.text
    assert hidden.json() == {"items": [], "has_more": False, "pinned": None}
    assert (await raw_client.get(path)).status_code == 404
    assert (await raw_client.get(f"{path}/participants")).status_code == 404
    refused = await raw_client.post(f"{path}/archive", headers=outsider.headers())
    assert refused.status_code == 404, refused.text
    assert await db.scalar(select(func.count()).select_from(Room)) == 1
    assert [event.action for event in await room_events(db)] == ["room.create"]


async def test_disabled_workspaces_can_find_archived_history_until_operator_stop(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    room_id = await create_room(raw_client, member)
    path = f"{ROOMS}/{room_id}"
    archived = await raw_client.post(f"{path}/archive", headers=member.headers())
    assert archived.status_code == 200, archived.text
    tenant = await db.get(Tenant, TENANT)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()
    active = await raw_client.get(ROOMS, params={"limit": 1})
    assert active.json()["items"] == []
    history_filter = {"include_archived": "true", "limit": 1}
    history = await raw_client.get(ROOMS, params=history_filter)
    assert history.status_code == 200, history.text
    assert [item["id"] for item in history.json()["items"]] == [room_id]
    assert history.json()["items"][0]["archived_at"] == archived.json()["archived_at"]

    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    for response in (
        await raw_client.get(ROOMS, params=history_filter),
        await raw_client.get(path),
        await raw_client.get(f"{path}/participants"),
        await raw_client.post(ROOMS, json={}, headers=member.headers()),
    ):
        assert response.status_code == 404, response.text


async def test_agent_membership_mutations_change_the_roster_and_emit_body_free_audit(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room_id = await create_room(raw_client, member)
    owner = UUID(member.body["user"]["id"])
    model = await make_model(db)
    agent = await make_agent(
        db,
        model_id=model.id,
        user_id=owner,
        tenant_id=TENANT,
        org_id=ORG,
        name="Synthetic writer",
        system_prompt="private-prompt@example.com",
    )
    await db.commit()
    path = f"{ROOMS}/{room_id}"
    identity = {"agent_id": str(agent.id), "display_name": "Synthetic writer"}
    candidates = await raw_client.get(f"{path}/agent-candidates")
    assert candidates.status_code == 200, candidates.text
    assert candidates.json() == {"items": [identity]}
    roster_identity = {
        "agent_id": str(agent.id),
        "display_name": f"Agent {agent.id.hex[:8]}",
        "availability": "available",
    }
    payload = {"agent_id": str(agent.id), "role": "writer"}
    invited = await raw_client.post(f"{path}/agents", json=payload, headers=member.headers())
    assert invited.status_code == 201, invited.text
    assert invited.json() == {**roster_identity, "role": "writer"}
    repeated = await raw_client.post(f"{path}/agents", json=payload, headers=member.headers())
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == invited.json()
    conflict = await raw_client.post(
        f"{path}/agents", json={**payload, "role": "reviewer"}, headers=member.headers()
    )
    assert conflict.status_code == 409, conflict.text

    agent_path = f"{path}/agents/{agent.id}"
    for _ in range(2):
        changed = await raw_client.patch(
            agent_path, json={"role": "reviewer"}, headers=member.headers()
        )
        assert changed.status_code == 200, changed.text
        assert changed.json() == {**roster_identity, "role": "reviewer"}
    roster = await raw_client.get(f"{path}/participants")
    assert roster.status_code == 200, roster.text
    assert roster.json()["agents"] == [{**roster_identity, "role": "reviewer"}]
    assert roster.json()["humans"] == [
        {
            "user_id": str(owner),
            "display_name": "Room member",
            "role": "owner",
            "sources": ["owner"],
        }
    ]
    refused = await raw_client.patch(
        agent_path, json={"role": "free-text@example.com"}, headers=member.headers()
    )
    assert refused.status_code == 422
    assert (await raw_client.post(f"{path}/archive", headers=member.headers())).status_code == 200
    for denied in (
        await raw_client.post(f"{path}/agents", json=payload, headers=member.headers()),
        await raw_client.patch(agent_path, json={"role": "writer"}, headers=member.headers()),
        await raw_client.delete(agent_path, headers=member.headers()),
    ):
        assert denied.status_code == 409, denied.text
        assert denied.json()["error"]["code"] == "ROOM_ARCHIVED"
    assert (await raw_client.post(f"{path}/restore", headers=member.headers())).status_code == 200
    removed = await raw_client.delete(agent_path, headers=member.headers())
    assert removed.status_code == 204 and removed.content == b""
    roster = await raw_client.get(f"{path}/participants")
    assert roster.json()["agents"] == []

    events = await room_events(db)
    assert [event.action for event in events] == [
        "room.create",
        "room.agent_invite",
        "room.agent_role_change",
        "room.archive",
        "room.restore",
        "room.agent_remove",
    ]
    agent_events = [event for event in events if event.action.startswith("room.agent_")]
    assert [event.event_metadata for event in agent_events] == [
        {"agent_id": str(agent.id), "role": "writer"},
        {"agent_id": str(agent.id), "role": "reviewer"},
        {"agent_id": str(agent.id)},
    ]
    assert all(
        event.target_id == room_id and event.actor_user_id == owner for event in agent_events
    )
