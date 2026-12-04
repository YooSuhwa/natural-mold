"""A protected human supplement resets an exhausted root budget once, on physical admission."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.config import settings
from app.database import bind_tenant
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room import RoomMemberPeriod
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services import conversation_run_queue_worker as worker
from app.services.conversation_run_state import transition_run
from app.services.room_work_budget import RoomBudgetExceeded, check_dispatch_budget
from app.services.room_work_commands import advance_room_work_command
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene

__all__ = ["scene"]


async def _complete(work: DirectWork, attempt_id: UUID) -> UUID:
    run_id, _ = await _start_first_run(work, attempt_id)
    async with TestSession() as db:
        await bind_tenant(db, work.actor)
        run = await db.get_one(ConversationRun, run_id)
        await transition_run(db, run, "completed")
        await db.commit()
    return run_id


async def _replacement(
    work: DirectWork,
    client: AsyncClient,
    attempt: RoomAssignment,
    operation: str,
    **fields: object,
) -> RoomAssignment:
    key = uuid4()
    result = await _send(client, work, operation, key, **fields)
    assert result.get("workStatus") == "stopping", result
    async with TestSession() as db:
        command = (
            await db.scalars(
                select(RoomWorkCommand).where(RoomWorkCommand.client_request_id == key)
            )
        ).one()
        await advance_room_work_command(db, command.id, authz=work.authz)
        await db.commit()
        assert command.status == "applied" and command.result_assignment_id is not None
        replacement = await db.get_one(RoomAssignment, command.result_assignment_id)
        assert (
            replacement.request_id == attempt.request_id and replacement.task_id == attempt.task_id
        )
        return replacement


async def test_fresh_supplement_resets_the_root_once_and_reassignment_charges_automatic(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_auto_run_limit", 1)
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Compare the two public reports",
        recipientIds=[{"kind": "agent", "id": str(scene.agents[0].id)}],
    )
    assert post.get("requestId") and post.get("messageId"), post
    request_id = UUID(str(post["requestId"]))
    async with TestSession() as db:
        original = (
            await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request_id))
        ).one()
    await _complete(scene, original.id)
    automatic = await _replacement(
        scene,
        client,
        original,
        "room_retry",
        assignmentId=str(original.id),
        messageId=post["messageId"],
        expectedVersion=1,
    )
    await _complete(scene, automatic.id)
    async with TestSession() as db:
        root = await db.get_one(RoomRequest, request_id)
        assert (root.auto_run_streak, root.max_auto_streak, root.run_count) == (1, 1, 2)
        with pytest.raises(RoomBudgetExceeded) as exhausted:
            await check_dispatch_budget(db, root, assignment_id=automatic.id)
        assert exhausted.value.reason == "auto_streak"

    key = uuid4()
    supplement = {"assignmentId": str(automatic.id), "text": "Also explain the change in revenue."}
    applied = await _send(client, scene, "room_followup", key, **supplement)
    assert applied.get("workStatus") == "applied", applied
    assert await _send(client, scene, "room_followup", key, **supplement) == applied
    followup_id = UUID(str(applied["assignmentId"]))
    assert followup_id not in {original.id, automatic.id}
    async with TestSession() as db:
        root = await db.get_one(RoomRequest, request_id)
        assert (root.auto_run_streak, root.run_count) == (1, 2)
        followup = await db.get_one(RoomAssignment, followup_id)
        assert (followup.request_id, followup.task_id) == (request_id, original.task_id)
        assert followup.supplement_id is not None and not followup.requester_supplement_consumed
    await _complete(scene, followup_id)
    async with TestSession() as db:
        root = await db.get_one(RoomRequest, request_id)
        assert (root.auto_run_streak, root.run_count) == (0, 3)
        assert (await db.get_one(RoomAssignment, followup_id)).requester_supplement_consumed
    assert await _send(client, scene, "room_followup", key, **supplement) == applied

    next_attempt = await _replacement(
        scene,
        client,
        followup,
        "room_assign",
        taskId=str(followup.task_id),
        expectedAssignmentId=str(followup.id),
        agentId=str(scene.agents[1].id),
    )
    assert next_attempt.supplement_id == followup.supplement_id
    await _complete(scene, next_attempt.id)
    async with TestSession() as db:
        root = await db.get_one(RoomRequest, request_id)
        assert (root.auto_run_streak, root.run_count) == (1, 4)
        receipts = (
            await db.execute(
                select(RoomAssignmentRun.assignment_id, RoomAssignmentRun.turn_kind)
                .where(RoomAssignmentRun.request_id == request_id)
                .order_by(RoomAssignmentRun.request_run_number)
            )
        ).all()
        assert receipts == [
            (original.id, "requester"),
            (automatic.id, "automatic"),
            (followup.id, "requester"),
            (next_attempt.id, "automatic"),
        ]


@pytest.mark.parametrize("lost", ["origin_receipt", "author_period"])
async def test_deferred_followup_needs_its_own_receipt_and_current_authorship_period(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Prepare the report",
        recipientIds=[{"kind": "agent", "id": str(scene.agents[0].id)}],
    )
    assert post.get("requestId"), post
    request_id = UUID(str(post["requestId"]))
    async with TestSession() as db:
        first = (
            await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request_id))
        ).one()
    await _complete(scene, first.id)
    key = uuid4()
    result = await _send(
        client,
        scene,
        "room_followup",
        key,
        assignmentId=str(first.id),
        text="Add the appendix to the report.",
    )
    assert result.get("workStatus") == "applied", result
    followup_id = UUID(str(result["assignmentId"]))
    async with TestSession() as db:
        delivery = (
            await db.scalars(select(RoomDelivery).where(RoomDelivery.assignment_id == followup_id))
        ).one()
        assert delivery.input_id is not None and delivery.conversation_id is not None
        conversation_id, input_id = delivery.conversation_id, delivery.input_id
        if lost == "origin_receipt":
            # The private control now points to a command for which there is no public receipt.
            # Membership, admitted supplement, target and root message remain valid.
            origin = (
                await db.scalars(
                    select(RoomWorkCommand).where(
                        RoomWorkCommand.room_id == scene.room.id,
                        RoomWorkCommand.client_request_id == key,
                    )
                )
            ).one()
            origin.client_request_id = uuid4()
        else:
            period = await db.get_one(RoomMemberPeriod, scene.period.id)
            period.ended_at = datetime.now(UTC)
        await db.commit()

    async def unexpected_launch(_: UUID) -> None:
        pytest.fail("An unproven room supplement reached a physical launch")

    monkeypatch.setattr(worker, "launch_claimed_input", unexpected_launch)
    assert await worker.dispatch_next_for_conversation(conversation_id) is None
    async with TestSession() as db:
        root = await db.get_one(RoomRequest, request_id)
        assert root.run_count == 1
        refused = await db.get_one(RoomAssignment, followup_id)
        assert refused.status == "rejected" and not refused.requester_supplement_consumed
        queued = await db.get_one(ConversationRunInput, input_id)
        assert queued.run_id is None and queued.status == "canceled"
        assert not list(
            await db.scalars(
                select(RoomAssignmentRun.id).where(RoomAssignmentRun.assignment_id == followup_id)
            )
        )
