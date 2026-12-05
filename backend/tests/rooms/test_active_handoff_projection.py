"""The office projects the requester's pinned handoff without choosing a newer result."""

from uuid import UUID, uuid4

from httpx import AsyncClient
from sqlalchemy import select

from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import claim_run_owner
from app.conversation_gate.room_text import read_room_text_policy
from app.models.agent import Agent
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.services.room_active_assignments import active_assignments
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_result_recovery import recover_room_result
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_commands import advance_room_work_command
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene
from tests.rooms.test_room_supplement_result_source import _finish, _Physical

__all__ = ["scene"]


async def _published(
    client: AsyncClient, scene: DirectWork, agent_id: UUID
) -> tuple[RoomAssignment, RoomAssignmentResult]:
    receipt = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Prepare a handoff document",
        recipientIds=[{"kind": "agent", "id": str(agent_id)}],
    )
    assignments = receipt["assignmentIds"]
    assert isinstance(assignments, list) and len(assignments) == 1
    assignment_id = UUID(assignments[0])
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
    scene: DirectWork, client: AsyncClient, room_share_sessions: None
) -> None:
    first, second = scene.agents
    async with TestSession() as db:
        (await db.get_one(Agent, first.id)).identity_mode = "per_user"
        await db.commit()
    predecessor, primary = await _published(client, scene, first.id)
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
