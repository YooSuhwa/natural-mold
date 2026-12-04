"""A held requester instruction may follow only the Room's authorized resume."""

import json
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.config import settings
from app.feature_settings import CHAT_STEER, with_feature
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.room_journal import RoomCommandReceipt
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services.conversation_run_state import transition_run
from app.services.room_followup_held import held_followup_pin, held_supplement_ids
from app.services.room_followup_runtime import register_followup_runtime
from app.services.room_result_grade import current_room_result_is_public
from app.services.room_work import dispatch_room_assignment
from tests.authz.h01_support import tuples
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.room_held_provider_fixture import (
    assert_held_model_delivery,
    enable_held_test_model,
)
from tests.rooms.test_room_answer_commands import PausedQuestion, _pause  # noqa: PLC2701
from tests.rooms.test_room_message_commands import send
from tests.rooms.test_room_retry_versions import scene

__all__ = ["scene"]


async def _enable_steer(scene: DirectWork, monkeypatch: pytest.MonkeyPatch) -> None:
    # Steering must be authorized both at the original run's acceptance and at delivery.
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    async with TestSession() as db:
        company = await db.get_one(Tenant, scene.actor.tenant_id)
        company.settings = with_feature(company.settings, CHAT_STEER, True)
        await db.commit()


async def _register_handler(scene: DirectWork, run_id: UUID) -> None:
    async with TestSession() as db:
        current = await db.get_one(ConversationRun, run_id, with_for_update=True)
        fence = claim_run_owner(current, "room-held-integration")
        await db.flush()
        context = await room_context_for_run(db, run_id, actor=scene.actor, authz=scene.authz)
        with run_fence_scope(fence):
            await register_followup_runtime(db, context, run_id)
        await db.commit()


async def _open_question(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> PausedQuestion:
    await _enable_steer(scene, monkeypatch)
    return await _pause(
        client, scene, monkeypatch, before_question=partial(_register_handler, scene)
    )


async def _send_followup(
    client: AsyncClient, scene: DirectWork, pause: PausedQuestion, key: UUID
) -> dict[str, object]:
    instruction = "Include the appendix in your next response."
    response = await send(
        client,
        str(scene.room.id),
        "room_followup",
        key=str(key),
        assignmentId=str(pause.assignment_id),
        text=instruction,
    )
    if response.status_code != 200:
        return {"http": response.status_code, "error": response.json()}
    frames = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    assert [frame["type"] for frame in frames] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert frames[1]["name"] == "moldy.command_receipt"
    for private in (instruction, str(pause.conversation_id), str(pause.run_id), pause.interrupt_id):
        assert private not in response.text
    return frames[1]["value"]


@pytest.mark.parametrize("change_branch", [False, True], ids=["same-branch", "changed-branch"])
async def test_held_text_only_binds_to_the_decided_child_on_its_original_branch(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, *, change_branch: bool
) -> None:
    await enable_held_test_model(scene.agents[0].model_id, monkeypatch)
    pause = await _open_question(scene, client, monkeypatch)
    key = uuid4()
    accepted = await _send_followup(client, scene, pause, key)
    assert accepted.get("assignmentId") == str(pause.assignment_id), accepted
    assert await _send_followup(client, scene, pause, key) == accepted
    async with TestSession() as db:
        supplement = (await db.scalars(select(RoomSupplement))).one()
        root = await db.get_one(RoomRequest, supplement.request_id)
        supplement_id = supplement.id
        before = (root.run_count, root.auto_run_streak)
        assert supplement.placement == "held" and supplement.source_run_id == pause.run_id
        assert (
            supplement.assignment_id == pause.assignment_id and supplement.delivery_run_id is None
        )
        assert supplement.dispatched_at is None
        parent = (
            await db.scalars(
                select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == pause.run_id)
            )
        ).one()
        attempt = await db.get_one(RoomAssignment, pause.assignment_id)
        assert await current_room_result_is_public(db, assignment=attempt, physical=parent)
        assert (
            await db.scalar(
                select(func.count(RoomAssignmentRun.id)).where(
                    RoomAssignmentRun.assignment_id == pause.assignment_id
                )
            )
            == 1
        )
        assert (await db.get_one(RoomQuestionWait, pause.wait_id)).status == "pending"

    answer = await send(
        client,
        str(scene.room.id),
        "room_answer",
        actor=None,
        key=str(uuid4()),
        **pause.fields("Friday"),
    )
    assert answer.status_code == 200, answer.text
    async with TestSession() as db:
        assert (await db.get_one(RoomQuestionWait, pause.wait_id)).status == "answered"
        if change_branch:
            # Select the same authentic graph head explicitly. The checkpoint still contains
            # the same answerable interrupt, but the held command pinned a different selector.
            head = await pause.saver.aget_tuple(
                {"configurable": {"thread_id": str(pause.conversation_id), "checkpoint_ns": ""}}
            )
            assert head is not None
            conversation = await db.get_one(Conversation, pause.conversation_id)
            assert conversation.active_branch_checkpoint_id is None
            conversation.active_branch_checkpoint_id = head.checkpoint["id"]
            await db.commit()
        permission = tuples(
            scene.actor.user_id, ("can_use", f"llm_model:{scene.agents[0].model_id}")
        )
        worker_authz = direct_work_authz(scene.room, scene.agents, extra=permission)
        await bind_request_authz(worker_authz)
        await dispatch_room_assignment(db, pause.assignment_id, authz=worker_authz)
        await db.commit()

    async with TestSession() as db:
        child = (
            await db.scalars(
                select(ConversationRun).where(ConversationRun.parent_run_id == pause.run_id)
            )
        ).one()
        assert (child.source, child.interrupt_id) == ("resume", pause.interrupt_id)
        assert (await db.get_one(RoomQuestionWait, pause.wait_id)).resumed_run_id == child.id
        assert (
            await held_followup_pin(
                db,
                scene.actor,
                await db.get_one(RoomAssignment, pause.assignment_id),
                await db.get_one(ConversationRun, pause.run_id),
                authz=worker_authz,
            )
            is None
        )
        mapping = (
            await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == child.id))
        ).one()
        assert mapping.assignment_id == pause.assignment_id and mapping.turn_kind == "resume"
        assert mapping.parent_run_id == pause.run_id
        assert not mapping.room_output_public_eligible
        assert not await current_room_result_is_public(
            db, assignment=await db.get_one(RoomAssignment, pause.assignment_id), physical=mapping
        )
        await transition_run(db, child, "running")
        await db.commit()
        context = await room_context_for_run(db, child.id, actor=scene.actor, authz=scene.authz)
        row = await db.get_one(RoomSupplement, supplement_id)
        root = await db.get_one(RoomRequest, row.request_id)
        assert (root.run_count, root.auto_run_streak) == (before[0] + 1, before[1])
        if change_branch:
            assert row.delivery_run_id is None
            assert row.review_required_at is not None
            assert await held_supplement_ids(db, context) == ()
        else:
            assert row.delivery_run_id == child.id
            assert row.review_required_at is None
            assert await held_supplement_ids(db, context) == (supplement_id,)
        # Binding to an authorized decision does not itself claim provider delivery.
        assert row.dispatched_at is None
    if not change_branch:
        await assert_held_model_delivery(context, supplement_id)


@pytest.mark.parametrize("loss", ["feature", "expired", "canceled", "interrupt-set"])
async def test_invalidated_wait_does_not_accept_held_text_or_start_work(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, loss: str
) -> None:
    pause = await _open_question(scene, client, monkeypatch)
    async with TestSession() as db:
        if loss == "feature":
            monkeypatch.setattr(settings, "chat_steer_enabled", False)
        elif loss == "expired":
            wait = await db.get_one(RoomQuestionWait, pause.wait_id)
            wait.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        elif loss == "canceled":
            parent = await db.get_one(ConversationRun, pause.run_id)
            parent.cancel_requested_at = datetime.now(UTC)
        else:
            parent = await db.get_one(ConversationRun, pause.run_id)
            parent.metadata_json = {
                **(parent.metadata_json or {}),
                "room_interrupts": {pause.interrupt_id: True, str(uuid4()): True},
            }
        await db.commit()
    response = await _send_followup(client, scene, pause, uuid4())
    assert response.get("http") in {404, 409}, response
    async with TestSession() as db:
        assert await db.scalar(select(func.count(RoomSupplement.id))) == 0
        assert (
            await db.scalar(
                select(func.count(RoomCommandReceipt.id)).where(
                    RoomCommandReceipt.operation == "room_followup"
                )
            )
            == 0
        )
        assert (
            await db.scalar(
                select(func.count(ConversationRun.id)).where(
                    ConversationRun.parent_run_id == pause.run_id
                )
            )
            == 0
        )
