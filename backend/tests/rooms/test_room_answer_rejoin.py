"""Returning to a Room never restores a private answer receipt from an earlier membership."""

from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.runtime import get_authz
from app.dependencies import get_org_context
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.room import Room
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_timeline_scope import timeline_scope
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.h01_support import tuples
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import periods
from tests.rooms.test_room_answer_commands import _count, _pause, _receipt
from tests.rooms.test_room_historical_author import _grant, _settle
from tests.rooms.test_room_message_commands import send
from tests.rooms.test_room_retry_versions import scene

__all__ = ["scene"]


async def test_rejoining_member_cannot_replay_their_previous_private_answer(
    scene: DirectWork, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor = unit_context(OTHER_USER_ID)
    room = str(scene.room.id)
    agent = scene.agents[0]
    rights = tuples(
        actor.user_id,
        ("can_view", f"room:{room}"),
        ("can_post", f"room:{room}"),
        ("can_request", f"room:{room}"),
        ("can_run", f"agent:{agent.id}"),
    )
    authz = direct_work_authz(scene.room, scene.agents, extra=rights)
    async with TestSession() as db:
        stored_room = await db.get_one(Room, scene.room.id)
        membership = _grant(stored_room, "user", actor.user_id)
        db.add_all(
            [
                membership,
                ResourceGrant(
                    tenant_id=actor.tenant_id,
                    org_id=actor.org_id,
                    resource_type="agent",
                    resource_id=agent.id,
                    relation="consumer",
                    principal_type="user",
                    principal_id=actor.user_id,
                ),
            ]
        )
        await _settle(db, stored_room, authz)
        membership_id = membership.id
    [original] = await periods(scene.room, actor.user_id)
    await bind_request_authz(authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: actor)
    target = await _pause(
        client, replace(scene, actor=actor, period=original, authz=authz), monkeypatch
    )
    text = "Use the original budget estimates"
    key = str(uuid4())
    payload = target.fields(text)
    accepted = _receipt(await send(client, room, "room_answer", key=key, **payload), target, text)

    for state in ("revoked", "active"):
        async with TestSession() as db:
            stored_room = await db.get_one(Room, scene.room.id)
            membership = await db.get_one(ResourceGrant, membership_id)
            membership.state = state
            await _settle(db, stored_room, authz)
        history = await periods(scene.room, actor.user_id)
        assert history[0].id == original.id and history[0].ended_at is not None
        if state == "active":
            assert (
                len(history) == 2 and history[1].id != original.id and history[1].ended_at is None
            )
            async with TestSession() as db:
                rejoined = await timeline_scope(db, actor, room_id=scene.room.id, authz=authz)
                assert rejoined.period_id == history[1].id and rejoined.writable
        async with TestSession() as db:
            with pytest.raises(AppError) as hidden:
                await timeline_scope(
                    db,
                    actor,
                    room_id=scene.room.id,
                    assignment_id=target.assignment_id,
                    authz=authz,
                )
            assert hidden.value.status == 404
        for request_id in (key, str(uuid4())):
            denied = await send(client, room, "room_answer", key=request_id, **payload)
            assert denied.status_code == 404
            assert str(accepted["receiptId"]) not in denied.text
            assert target.answer_token not in denied.text

    assert await _count() == 1
    async with TestSession() as db:
        wait = await db.get_one(RoomQuestionWait, target.wait_id)
        assert wait.status == "answered" and wait.resumed_run_id is None
        assert list(await db.scalars(select(ConversationRun.id))) == [target.run_id]
