"""The office projects the requester's pinned handoff without choosing a newer result."""

from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.runtime import get_authz
from app.chat_recovery.fence import claim_run_owner
from app.conversation_gate.room_text import read_room_text_policy
from app.models.agent import Agent
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.services import room_file_objects
from app.services.room_active_assignments import active_assignments, read_office_collaboration
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_result_projection import resolve_public_result_reply
from app.services.room_result_recovery import recover_room_result
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_commands import advance_room_work_command
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import OTHER_USER_ID, allow
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.office_fixture import enable_office
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene
from tests.rooms.test_room_supplement_result_source import _finish, _Physical

__all__ = ["scene"]


async def _published(
    client: AsyncClient, scene: DirectWork, agent_id: UUID, *, files: tuple[str, ...] = ()
) -> tuple[RoomAssignment, RoomAssignmentResult]:
    receipt = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Prepare a handoff document",
        recipientIds=[{"kind": "agent", "id": str(agent_id)}],
        fileVersionIds=list(files),
    )
    assignments = receipt["assignmentIds"]
    assert isinstance(assignments, list) and len(assignments) == 1
    return await _finish_and_publish(client, scene, UUID(assignments[0]))


async def _finish_and_publish(
    client: AsyncClient, scene: DirectWork, assignment_id: UUID
) -> tuple[RoomAssignment, RoomAssignmentResult]:
    run_id, _ = await _start_first_run(scene, assignment_id)
    async with TestSession() as db:
        context = await room_context_for_run(db, run_id, actor=scene.actor, authz=scene.authz)
        policy = await read_room_text_policy(db, context.tenant_id)
        run = await db.get_one(ConversationRun, run_id)
        fence = claim_run_owner(run, "handoff-test-worker")
        await db.commit()
    source, _ = await _finish(_Physical(scene, client, context, run_id, policy, fence), ["answer"])
    assert source is not None
    result_id = await recover_room_result(scene.actor, run_id)
    assert result_id is not None
    async with TestSession() as db:
        result = await db.get_one(RoomAssignmentResult, result_id)
    if not result.was_room_safe:
        release = await _send(
            client,
            scene,
            "room_publish",
            uuid4(),
            assignmentId=str(assignment_id),
            resultId=str(result_id),
            expectedVersion=result.version,
        )
        assert release["resultId"] == str(result_id)
    async with TestSession() as db:
        return await db.get_one(RoomAssignment, assignment_id), await db.get_one(
            RoomAssignmentResult, result_id
        )


async def test_office_only_returns_the_authorized_pinned_result_and_material(
    scene: DirectWork,
    client: AsyncClient,
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    room_share_sessions: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first, second = scene.agents
    async with TestSession() as db:
        (await db.get_one(Agent, first.id)).identity_mode = "per_user"
        await enable_office(db, scene.actor.tenant_id)
    request_policy = direct_work_authz(
        scene.room, scene.agents, extra=allow(("can_edit_room", f"room:{scene.room.id}"))
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: request_policy)
    store = LocalObjectStore(tmp_path)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    base = f"/api/rooms/{scene.room.id}"
    csrf = _authorize_client(raw_client, scene.actor)
    content = b"Published input for the handoff"
    uploaded = await raw_client.post(
        f"{base}/files",
        headers={
            "Content-Type": "text/plain",
            "X-Room-Filename": "source.txt",
            "X-Client-Request-Id": str(uuid4()),
            "X-CSRF-Token": csrf,
        },
        content=content,
    )
    assert uploaded.status_code == 201, uploaded.text
    version_id = uploaded.json()["id"]
    predecessor, primary = await _published(client, scene, first.id, files=(version_id,))
    _, material = await _published(client, scene, second.id)
    handoff = {
        "purpose": "review",
        "resultId": str(primary.id),
        "version": primary.version,
        "materials": [{"resultId": str(material.id), "version": material.version}],
    }
    for wrong in (
        {**handoff, "version": primary.version + 1},
        {**handoff, "materials": [{"resultId": str(material.id), "version": material.version + 1}]},
    ):
        rejected = await _send(
            client,
            scene,
            "room_assign",
            uuid4(),
            taskId=str(predecessor.task_id),
            expectedAssignmentId=str(predecessor.id),
            agentId=str(second.id),
            handoff=wrong,
        )
        assert rejected == {"http": 404}
    receipt = await _send(
        client,
        scene,
        "room_assign",
        uuid4(),
        taskId=str(predecessor.task_id),
        expectedAssignmentId=str(predecessor.id),
        agentId=str(second.id),
        handoff=handoff,
    )
    assert receipt["workStatus"] in ("applied", "stopping"), receipt
    reader = unit_context(OTHER_USER_ID)
    authz = direct_work_authz(
        scene.room,
        scene.agents,
        extra=[(f"user:{reader.user_id}", "can_view", f"room:{scene.room.id}")],
    )
    async with TestSession() as db:
        command = (
            await db.scalars(
                select(RoomWorkCommand).where(
                    RoomWorkCommand.client_request_id == UUID(str(receipt["clientRequestId"]))
                )
            )
        ).one()
        await advance_room_work_command(db, command.id, authz=scene.authz)
        assert command.status == "applied"
        db.add(
            ResourceGrant(
                tenant_id=reader.tenant_id,
                org_id=reader.org_id,
                resource_type="room",
                resource_id=scene.room.id,
                relation="member",
                principal_type="user",
                principal_id=reader.user_id,
            )
        )
        await seed_confirmed_membership(db, reader.user_id, scene.room)
        await project_room_statuses(db, scene.actor, scene.room.id)
        await db.commit()
        successor = (
            await db.scalars(
                select(RoomAssignment).where(
                    RoomAssignment.task_id == predecessor.task_id, RoomAssignment.attempt_no == 2
                )
            )
        ).one()
        for actor in (scene.actor, reader):
            scope = await timeline_scope(db, actor, room_id=scene.room.id, authz=authz)
            [plain] = (await active_assignments(db, actor, scope)).items
            [active] = (
                await active_assignments(db, actor, scope, include_collaboration=True)
            ).items
            assert active.assignment_id == plain.assignment_id == successor.id
            assert "collaboration" not in plain.model_dump(exclude_none=True)
            wire = active.model_dump(mode="json", by_alias=True, exclude_none=True)
            if actor == scene.actor:
                assert wire["collaboration"] == {
                    "requestId": str(predecessor.request_id),
                    "handoff": handoff,
                }
            else:
                assert "collaboration" not in wire

    completed, _ = await _finish_and_publish(client, scene, successor.id)
    assert completed.status == "completed"
    # Use the same assignment and requester for both reads. The second policy
    # revokes the successor agent's run grant while preserving room membership.
    revoked = direct_work_authz(scene.room, [first])
    async with TestSession() as db:
        await project_room_statuses(db, scene.actor, scene.room.id)
        await db.commit()
        for actor, policy, may_read_handoff in (
            (scene.actor, authz, True),
            (scene.actor, revoked, False),
            (reader, authz, False),
        ):
            scope = await timeline_scope(db, actor, room_id=scene.room.id, authz=policy)
            assert not (await active_assignments(db, actor, scope)).items
            history = await read_office_collaboration(db, actor, scope, (successor.id,))
            [work] = history.assignments
            assert work.id == successor.id and work.status == "completed"
            assert work.detail_allowed is may_read_handoff
            wire = work.model_dump(mode="json", by_alias=True, exclude_none=True)
            request_policy = policy
            await bind_request_authz(policy)
            _authorize_client(raw_client, actor)
            response = await raw_client.get(
                f"{base}/office-collaboration", params={"assignment_ids": str(successor.id)}
            )
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "private, no-store"
            assert response.json()["assignments"] == [wire]
            if may_read_handoff:
                assert wire["handoff"] == handoff
            else:
                assert "handoff" not in wire
                assert str(material.id) not in str(wire)
            for result in (primary, material):
                visible = await resolve_public_result_reply(
                    db, actor, scene.room.id, result.id, authz=policy
                )
                assert visible is not None and visible.version == result.version
            source_file = await raw_client.get(f"{base}/files/{version_id}/preview")
            assert source_file.status_code == 200, source_file.text
            assert source_file.content == content
