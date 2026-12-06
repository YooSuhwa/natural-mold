"""A retry authorizes one immutable input revision for one target in a shared request."""

import json
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_input
from app.authz.room_work_audience import RoomPostAudience, require_room_work_audience
from app.authz.runtime import get_authz
from app.config import settings
from app.database import bind_tenant
from app.dependencies import get_org_context
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomDelivery
from app.services import conversation_run_queue_worker as worker
from app.services.ag_ui_start_input import start_message_id
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_commands import advance_room_work_command
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.h01_support import tuples
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz, make_direct_work
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_message_commands import send


async def _send(
    client: AsyncClient, scene: DirectWork, operation: str, key: UUID, **fields: object
) -> dict[str, object]:
    response = await send(client, str(scene.room.id), operation, actor=None, key=str(key), **fields)
    if response.status_code != 200:
        return {"http": response.status_code}
    events = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    assert [event["type"] for event in events] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    return events[1]["value"]


async def _start_first_run(scene: DirectWork, attempt_id: UUID) -> tuple[UUID, UUID]:
    async with TestSession() as db:
        delivery = await dispatch_room_assignment(db, attempt_id, authz=scene.authz)
        assert delivery.input_id is not None and delivery.conversation_id is not None
        input_id = delivery.input_id
        await db.commit()
        context = await room_context_for_input(db, input_id, actor=scene.actor, authz=scene.authz)
        claim = await claim_next_input(db, conversation_id=context.conversation_id, context=context)
        assert claim is not None
        await transition_run(db, claim.run, "running")
        await db.commit()
        stored = await db.get_one(ConversationRun, claim.run.id, populate_existing=True)
        from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION

        assert (stored.metadata_json or {}).get("room_control_version") == ROOM_CONTROL_VERSION
        return claim.run.id, input_id


@pytest.fixture
async def scene(
    concurrent_sqlite_sessions: None, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> DirectWork:
    async with TestSession() as db:
        work = await make_direct_work(db, agent_count=2)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(worker, "async_session", TestSession)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: work.actor)
    await bind_request_authz(work.authz)
    return work


async def test_running_target_uses_only_the_edited_version_that_was_requested(
    scene: DirectWork, client: AsyncClient
) -> None:
    first, second = scene.agents
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="First version",
        recipientIds=[{"kind": "agent", "id": str(agent.id)} for agent in scene.agents],
    )
    assert post.get("messageVersion") == 1, post
    message = str(post["messageId"])
    request_id = UUID(str(post["requestId"]))
    attempts = select(RoomAssignment).where(RoomAssignment.request_id == request_id)
    async with TestSession() as db:
        by_agent = {row.agent_id: row for row in await db.scalars(attempts)}
        original, sibling = by_agent[first.id], by_agent[second.id]
        assert original.input_version == sibling.input_version == 1
    run_id, original_input_id = await _start_first_run(scene, original.id)

    async def edit(version: int, text: str) -> None:
        result = await _send(
            client,
            scene,
            "room_edit",
            uuid4(),
            messageId=message,
            expectedVersion=version,
            text=text,
        )
        assert result.get("messageVersion") == version + 1, result

    same_version = {"assignmentId": str(original.id), "messageId": message, "expectedVersion": 1}
    assert await _send(client, scene, "room_retry", uuid4(), **same_version) == {"http": 409}
    foreign = {**same_version, "messageId": str(scene.message.id)}
    assert await _send(client, scene, "room_retry", uuid4(), **foreign) == {"http": 404}
    await edit(1, "Second version")
    key = uuid4()
    retry = {"messageId": message, "assignmentId": str(original.id), "expectedVersion": 2}
    waiting = await _send(client, scene, "room_retry", key, **retry)
    assert waiting.get("workStatus") == "waiting", waiting
    assert waiting["assignmentId"] == str(original.id)
    await edit(2, "Third version")
    assert await _send(client, scene, "room_retry", key, **retry) == waiting
    conflicting = {**retry, "expectedVersion": 3}
    assert await _send(client, scene, "room_retry", key, **conflicting) == {"http": 409}
    assert await _send(client, scene, "room_retry", uuid4(), **retry) == {"http": 409}

    async with TestSession() as db:
        command = (
            await db.scalars(
                select(RoomWorkCommand).where(RoomWorkCommand.client_request_id == key)
            )
        ).one()
        await advance_room_work_command(db, command.id, authz=scene.authz)
        await db.commit()
        assert command.status == "ready"
        current = await db.get_one(RoomAssignment, original.id)
        assert current.is_current and current.status == "running" and current.input_version == 1
    async with TestSession() as db:
        await bind_tenant(db, scene.actor)
        run = await db.get_one(ConversationRun, run_id)
        assert run.cancel_requested_at is None
        await transition_run(db, run, "completed")
        await db.commit()
    async with TestSession() as db:
        await advance_room_work_command(db, command.id, authz=scene.authz)
        await db.commit()
        rows = list(await db.scalars(attempts))
        assert len(rows) == 3
        new = next(row for row in rows if row.id not in {original.id, sibling.id})
        assert (new.agent_id, new.task_id, new.attempt_no) == (
            original.agent_id,
            original.task_id,
            2,
        )
        assert new.is_current and new.input_version == 2 and str(new.input_message_id) == message
        assert (await db.get_one(RoomRequest, request_id)).input_version == 1
        assert (await db.get_one(RoomAssignment, sibling.id)).input_version == 1
        assert not (await db.get_one(RoomAssignment, original.id)).is_current
        new_delivery = (
            await db.scalars(select(RoomDelivery).where(RoomDelivery.assignment_id == new.id))
        ).one()
        assert new_delivery.input_id is not None
        old_input = await db.get_one(ConversationRunInput, original_input_id)
        new_input = await db.get_one(ConversationRunInput, new_delivery.input_id)
        for row, text in ((old_input, "First version"), (new_input, "Second version")):
            graph_id = start_message_id(
                row.conversation_id, str(row.id), "room-post", protected=True
            )
            assert row.input_payload == {
                "messages": [{"role": "user", "id": graph_id, "content": text}]
            }
    assert await _send(client, scene, "room_retry", key, **retry) == waiting


async def test_explicit_retry_cannot_use_a_deleted_message(
    scene: DirectWork, client: AsyncClient
) -> None:
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Version awaiting delivery",
        recipientIds=[{"kind": "agent", "id": str(agent.id)} for agent in scene.agents],
    )
    assert post.get("messageVersion") == 1, post
    assignment_ids = post["assignmentIds"]
    assert isinstance(assignment_ids, list) and len(assignment_ids) == 2
    deleted = await _send(
        client, scene, "room_delete", uuid4(), messageId=post["messageId"], expectedVersion=1
    )
    assert deleted.get("messageVersion") == 2, deleted
    retry = await _send(
        client,
        scene,
        "room_retry",
        uuid4(),
        assignmentId=assignment_ids[0],
        messageId=post["messageId"],
        expectedVersion=2,
    )
    assert retry == {"http": 409}
    async with TestSession() as db:
        attempts = list(
            await db.scalars(
                select(RoomAssignment).where(
                    RoomAssignment.request_id == UUID(str(post["requestId"])),
                )
            )
        )
        assert {str(row.id) for row in attempts} == set(assignment_ids)
        assert all(row.is_current and row.input_version == 1 for row in attempts)
        assert not list(await db.scalars(select(RoomWorkCommand.id)))


async def test_manager_with_post_and_execution_access_cannot_repeat_the_authors_work(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    room, manager = scene.room, unit_context(OTHER_USER_ID)
    room_ref = f"room:{room.id}"
    rights = tuples(
        manager.user_id,
        ("can_view", room_ref),
        ("can_manage_work", room_ref),
        ("can_request", room_ref),
        *[("can_run", f"agent:{agent.id}") for agent in scene.agents],
    )
    authz = direct_work_authz(room, scene.agents, extra=rights)
    async with TestSession() as db:
        db.add(
            ResourceGrant(
                tenant_id=room.tenant_id,
                org_id=room.org_id,
                resource_type="room",
                resource_id=room.id,
                relation="manager",
                principal_type="user",
                principal_id=manager.user_id,
            )
        )
        await seed_confirmed_membership(db, manager.user_id, room)
        await db.commit()
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="A request from the original author",
        recipientIds=[{"kind": "agent", "id": str(agent.id)} for agent in scene.agents],
    )
    message_id = UUID(str(post["messageId"]))
    assignments = post["assignmentIds"]
    assert isinstance(assignments, list) and len(assignments) == 2
    edit = await _send(
        client,
        scene,
        "room_edit",
        uuid4(),
        messageId=str(message_id),
        expectedVersion=1,
        text="Reviewed draft",
    )
    assert edit["messageVersion"] == 2
    async with TestSession() as db:
        await require_room_work_audience(
            db, manager, room.id, RoomPostAudience(message_id), authz=authz
        )
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: manager)
    denied = await _send(
        client,
        scene,
        "room_retry",
        uuid4(),
        messageId=str(message_id),
        assignmentId=assignments[0],
        expectedVersion=2,
    )
    assert denied == {"http": 404}
    async with TestSession() as db:
        assert not list(await db.scalars(select(RoomWorkCommand.id)))
