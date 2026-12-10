"""The public adapter accepts only typed controls tied to the actor's retained root."""

import json
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.runtime import get_authz
from app.config import settings
from app.dependencies import get_org_context
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.services import conversation_run_queue_worker as worker
from app.services.room_task_controls import (
    RoomCancel,
    RoomRetry,
    RoomTaskControl,
    authorize_task_control,
    execute_task_control,
)
from tests.conftest import TestSession
from tests.rooms.room_work_command_fixture import make_command_work
from tests.rooms.test_room_message_commands import receipt, send


def _result(response: Response) -> dict:
    assert response.status_code == 200, response.text
    events = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    assert [item["type"] for item in events] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert events[1]["name"] == "moldy.command_receipt"
    return events[1]["value"]


@pytest.mark.parametrize(
    "fields",
    [
        {"operation": "room_cancel", "assignmentId": str(uuid4()), "text": "input"},
        {
            "operation": "room_retry",
            "assignmentId": str(uuid4()),
            "messageId": str(uuid4()),
            "expectedVersion": True,
        },
        {"operation": "room_assign", "taskId": str(uuid4()), "agentId": str(uuid4())},
        {"operation": "room_answer", "assignmentId": str(uuid4()), "text": "input"},
        {"operation": "room_followup", "assignmentId": str(uuid4()), "text": "input"},
    ],
)
def test_task_command_rejects_untyped_untested_or_ambiguous_fields(
    fields: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(RoomTaskControl).validate_python({"clientRequestId": str(uuid4()), **fields})


async def test_manager_stops_exact_attempt_and_loses_receipt_access_when_demoted(
    db: AsyncSession,
) -> None:
    work = await make_command_work(db)
    command = RoomCancel(
        operation="room_cancel", assignmentId=work.original, clientRequestId=uuid4()
    )
    async with TestSession() as transaction:
        receipt = await execute_task_control(
            transaction, work.manager, work.scene.room.id, command, authz=work.authz
        )
        await transaction.commit()
    assert receipt == {
        "taskId": str(work.task_id),
        "assignmentId": str(work.original),
        "workStatus": "applied",
    }
    assert (await work.attempts())[0].status == "canceled"
    grant = await db.scalar(
        select(ResourceGrant).where(
            ResourceGrant.resource_type == "room",
            ResourceGrant.resource_id == work.scene.room.id,
            ResourceGrant.principal_id == work.manager.user_id,
        )
    )
    assert grant is not None
    grant.relation = "member"
    await db.commit()
    async with TestSession() as transaction:
        with pytest.raises(AppError) as denied:
            await authorize_task_control(
                transaction,
                work.manager,
                work.scene.room.id,
                command,
                replay=True,
                authz=work.authz,
            )
    assert denied.value.status in {403, 404}


async def test_manager_cannot_reissue_someone_elses_edited_request(db: AsyncSession) -> None:
    work = await make_command_work(db)
    command = RoomRetry(
        operation="room_retry",
        assignmentId=work.original,
        messageId=uuid4(),
        expectedVersion=2,
        clientRequestId=uuid4(),
    )
    async with TestSession() as transaction:
        with pytest.raises(AppError) as denied:
            await execute_task_control(
                transaction, work.manager, work.scene.room.id, command, authz=work.authz
            )
    assert denied.value.status == 404
    assert await db.scalar(select(RoomWorkCommand.id)) is None


@pytest.mark.parametrize("choice", ["accept", "reject"])
async def test_proposed_target_preserves_requester_consent(
    choice: str,
    concurrent_sqlite_sessions: None,
    test_app: FastAPI,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with TestSession() as db:
        work = await make_command_work(db)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(worker, "async_session", TestSession)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: work.scene.actor)
    await bind_request_authz(work.authz)
    room = str(work.scene.room.id)
    root = receipt(
        await send(
            client,
            room,
            "room_post",
            text="Check the project records",
            recipientIds=[{"kind": "agent", "id": str(work.scene.agents[0].id)}],
        ),
        room,
        "room_post",
    )
    async with TestSession() as db:
        attempt = await db.get_one(RoomAssignment, UUID(root["assignmentIds"][0]))
        task_id, initial = attempt.task_id, attempt.id
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: work.manager)
    proposal = await send(
        client,
        room,
        "room_assign",
        taskId=str(task_id),
        expectedAssignmentId=str(initial),
        agentId=str(work.new_agent_id),
    )
    result = _result(proposal)
    assert result["workStatus"] == "proposed"
    async with TestSession() as db:
        assert list(
            await db.scalars(select(RoomAssignment.id).where(RoomAssignment.task_id == task_id))
        ) == [initial]
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: work.scene.actor)
    decision = await send(
        client,
        room,
        "room_decide_assignment",
        taskId=str(task_id),
        expectedAssignmentId=str(initial),
        proposalId=result["proposalId"],
        decision=choice,
    )
    outcome = _result(decision)
    assert outcome["workStatus"] == ("applied" if choice == "accept" else "rejected")
    async with TestSession() as db:
        attempts = list(
            await db.scalars(
                select(RoomAssignment)
                .where(RoomAssignment.task_id == task_id)
                .order_by(RoomAssignment.attempt_no)
            )
        )
    assert attempts[0].id == initial
    if choice == "accept":
        assert len(attempts) == 2 and attempts[1].agent_id == work.new_agent_id
        assert attempts[1].input_version == attempts[0].input_version == 1
    else:
        assert len(attempts) == 1 and attempts[0].is_current
    receipt(
        await send(client, room, "room_delete", messageId=root["messageId"], expectedVersion=1),
        room,
        "room_delete",
    )
    follow = await send(
        client,
        room,
        "room_assign",
        taskId=str(task_id),
        expectedAssignmentId=str(attempts[-1].id),
        agentId=str(work.new_agent_id),
    )
    assert (follow.status_code, follow.json()["error"]["code"]) == (409, "ROOM_WORK_STALE")
