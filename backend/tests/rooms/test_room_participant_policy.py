"""Publication of room participants and invitees remains scoped after detector work."""

from collections.abc import Iterable
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.migrations.org_authz_v1.contracts import ORG, TENANT
from app.models.agent import Agent
from app.models.room import RoomAgent
from app.services import rooms_participants
from tests.conftest import AuthSession, make_agent, make_model
from tests.rooms.management_api_fixture import ROOMS, member
from tests.rooms.test_room_metadata_reads import (
    PRIVATE,
    _created_room,
    _policy,
)

__all__ = ["member"]


async def _agent(db: AsyncSession, owner: UUID) -> Agent:
    model = await make_model(db)
    agent = await make_agent(
        db,
        model_id=model.id,
        user_id=owner,
        tenant_id=TENANT,
        org_id=ORG,
        name=f"Writer {PRIVATE}",
        description=f"Hidden description {PRIVATE}",
    )
    await db.commit()
    return agent


async def test_invite_stores_and_replays_only_the_inspected_name(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    room, _ = await _created_room(raw_client, member, db)
    agent = await _agent(db, UUID(member.body["user"]["id"]))
    await _policy(db)
    path = f"{ROOMS}/{room.id}"
    candidates = await raw_client.get(f"{path}/agent-candidates", params={"search": PRIVATE})
    assert candidates.status_code == 200 and candidates.json() == {"items": []}
    payload = {"agent_id": str(agent.id), "role": "writer"}
    first = await raw_client.post(f"{path}/agents", json=payload, headers=member.headers())
    assert first.status_code == 201, first.text
    assert first.json()["display_name"] == "Writer [이메일]"
    assert (
        await db.scalar(
            select(RoomAgent.agent_name_snapshot).where(
                RoomAgent.room_id == room.id, RoomAgent.agent_id_snapshot == agent.id
            )
        )
        == "Writer [이메일]"
    )
    again = await raw_client.post(f"{path}/agents", json=payload, headers=member.headers())
    assert again.status_code == 200 and again.json() == first.json()
    role = await raw_client.patch(
        f"{path}/agents/{agent.id}", json={"role": "reviewer"}, headers=member.headers()
    )
    assert role.status_code == 200 and role.json()["display_name"] == "Writer [이메일]"
    roster = await raw_client.get(f"{path}/participants")
    assert roster.status_code == 200 and roster.json()["agents"] == [role.json()]
    assert PRIVATE not in first.text + again.text + role.text + roster.text


@pytest.mark.parametrize("route", ["participants", "agent-candidates", "agents"])
@pytest.mark.parametrize("race", ["policy", "detector"])
async def test_no_stale_names_leave_standalone_endpoints(
    raw_client: AsyncClient,
    db: AsyncSession,
    member: AuthSession,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    race: str,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    room, _ = await _created_room(raw_client, member, db)
    agent = await _agent(db, UUID(member.body["user"]["id"]))
    await _policy(db)
    inspected = rooms_participants.inspect_display_names
    seen = False

    async def compete(policy: GatePolicy, values: Iterable[str]) -> dict[str, str | None]:
        nonlocal seen
        seen = True
        if race == "detector":
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        approved = await inspected(policy, values)
        await _policy(db, action="block")
        return approved

    monkeypatch.setattr(rooms_participants, "inspect_display_names", compete)
    path = f"{ROOMS}/{room.id}/{route}"
    response = (
        await raw_client.post(
            path, json={"agent_id": str(agent.id), "role": "writer"}, headers=member.headers()
        )
        if route == "agents"
        else await raw_client.get(path)
    )
    assert seen
    reason = GateReason.DETECTOR_UNAVAILABLE if race == "detector" else GateReason.STALE_POLICY
    assert response.status_code in {409, 422, 503}, response.text
    assert reason.value in response.text and PRIVATE not in response.text
    assert (
        await db.scalar(select(func.count(RoomAgent.id)).where(RoomAgent.room_id == room.id)) == 0
    )


@pytest.mark.parametrize("route", ["agent-candidates", "agents"])
async def test_agent_renamed_while_inspecting_cannot_be_published(
    raw_client: AsyncClient,
    db: AsyncSession,
    member: AuthSession,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    room, _ = await _created_room(raw_client, member, db)
    agent = await _agent(db, UUID(member.body["user"]["id"]))
    await _policy(db)
    original = rooms_participants.inspect_display_names

    async def rename(policy: GatePolicy, values: Iterable[str]) -> dict[str, str | None]:
        names = await original(policy, values)
        agent.name = "Different identity label"
        await db.commit()
        return names

    monkeypatch.setattr(rooms_participants, "inspect_display_names", rename)
    path = f"{ROOMS}/{room.id}/{route}"
    response = (
        await raw_client.post(
            path, json={"agent_id": str(agent.id), "role": "writer"}, headers=member.headers()
        )
        if route == "agents"
        else await raw_client.get(path)
    )
    assert GateReason.STALE_POLICY.value in response.text
    assert PRIVATE not in response.text and "Different identity label" not in response.text
    assert not await db.scalar(select(RoomAgent.id).where(RoomAgent.room_id == room.id))


@pytest.mark.parametrize("route", ["participants", "agent-candidates", "agents"])
async def test_lost_room_access_during_inspection_denies_roster_and_invites(
    raw_client: AsyncClient,
    db: AsyncSession,
    member: AuthSession,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    from datetime import UTC, datetime

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    room, _ = await _created_room(raw_client, member, db)
    agent = await _agent(db, UUID(member.body["user"]["id"]))
    await _policy(db)
    original = rooms_participants.inspect_display_names

    async def close_room(policy: GatePolicy, values: Iterable[str]) -> dict[str, str | None]:
        approved = await original(policy, values)
        room.deleted_at = datetime.now(UTC)
        await db.commit()
        return approved

    monkeypatch.setattr(rooms_participants, "inspect_display_names", close_room)
    path = f"{ROOMS}/{room.id}/{route}"
    response = (
        await raw_client.post(
            path, json={"agent_id": str(agent.id), "role": "writer"}, headers=member.headers()
        )
        if route == "agents"
        else await raw_client.get(path)
    )
    assert response.status_code == 404, response.text
    assert PRIVATE not in response.text
    assert not await db.scalar(select(RoomAgent.id).where(RoomAgent.room_id == room.id))
