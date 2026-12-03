"""Active Room follow-ups require their current handler and survive a final-call race."""

from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.config import settings
from app.feature_settings import CHAT_STEER, with_feature
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.room_journal import RoomEvent
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.conversation_run_state import transition_run
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_followup_runtime import register_followup_runtime
from app.services.room_followup_steer import room_steer_target, steer_target_digest
from app.services.room_timeline_observation import encode_group
from app.services.room_timeline_projection import project_room_event
from app.services.room_timeline_scope import timeline_scope
from app.services.room_timeline_snapshot import snapshot_page, snapshot_response
from app.services.room_timeline_supplements import project_supplement_review
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_retry_versions import _send, _start_first_run
from tests.rooms.test_room_retry_versions import scene as scene


@pytest.mark.parametrize("cancel", [False, True], ids=["completed", "canceled"])
async def test_current_handler_and_final_call_race(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, scene.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, CHAT_STEER, True)
        await db.commit()
    posted = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Write a short answer.",
        recipientIds=[{"kind": "agent", "id": str(scene.agents[0].id)}],
    )
    request_id = UUID(str(posted["requestId"]))
    async with TestSession() as db:
        attempt = (
            await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request_id))
        ).one()
        attempt_id = attempt.id
    run_id, input_id = await _start_first_run(scene, attempt_id)

    async with TestSession() as db:
        attempt = await db.get_one(RoomAssignment, attempt_id)
        assert await room_steer_target(db, scene.actor, attempt, authz=scene.authz) is None
        context = await room_context_for_run(
            db, run_id, actor=scene.actor, input_id=input_id, authz=scene.authz
        )
        run = await db.get_one(ConversationRun, run_id)
        fence = claim_run_owner(run, "room-graph-owner")
        await db.flush()
        with run_fence_scope(fence):
            await register_followup_runtime(db, context, run_id)
        await db.commit()
    async with TestSession() as db:
        attempt = await db.get_one(RoomAssignment, attempt_id)
        target = await room_steer_target(db, scene.actor, attempt, authz=scene.authz)
        assert (
            target is not None and target.source_run_id == run_id and target.placement == "running"
        )
        assert target.source_input_id == input_id and steer_target_digest(target) is not None
        run = await db.get_one(ConversationRun, run_id)
        fence = claim_run_owner(run, "replacement-process")
        await db.commit()
        assert await room_steer_target(db, scene.actor, attempt, authz=scene.authz) is None
        context = await room_context_for_run(
            db, run_id, actor=scene.actor, input_id=input_id, authz=scene.authz
        )
        with run_fence_scope(fence):
            await register_followup_runtime(db, context, run_id)
        await db.commit()

    request_key = uuid4()
    response = await _send(
        client,
        scene,
        "room_followup",
        request_key,
        assignmentId=str(attempt_id),
        text="Include the calendar.",
    )
    assert response.get("assignmentId") == str(attempt_id), response
    assert response["workStatus"] == "waiting"
    assert (
        await _send(
            client,
            scene,
            "room_followup",
            request_key,
            assignmentId=str(attempt_id),
            text="Include the calendar.",
        )
        == response
    )
    if cancel:
        stopped = await _send(client, scene, "room_cancel", uuid4(), assignmentId=str(attempt_id))
        assert stopped.get("assignmentId") == str(attempt_id), stopped
    async with TestSession() as db:
        item = (
            await db.scalars(
                select(RoomSupplement).where(RoomSupplement.assignment_id == attempt_id)
            )
        ).one()
        assert item.source_run_id == run_id and item.source_input_id == input_id
        assert item.review_required_at is None and item.dispatched_at is None
        root = await db.get_one(RoomRequest, request_id)
        before = root.run_count, root.auto_run_streak
        current = await db.get_one(ConversationRun, run_id)
        if cancel:
            assert current.cancel_requested_at is not None
            await transition_run(
                db, current, "canceled", cancellation_ack_worker_id="replacement-process"
            )
        else:
            await transition_run(db, current, "completed")
        await db.commit()
    async with TestSession() as db:
        await project_room_statuses(db, scene.actor, scene.room.id)
        await project_room_statuses(db, scene.actor, scene.room.id)
        events = (
            await db.scalars(
                select(RoomEvent).where(RoomEvent.kind == "supplement.review_required")
            )
        ).all()
        assert len(events) == 1
        assert (
            events[0].audience == "requester" and events[0].recipient_user_id == scene.actor.user_id
        )
        assert events[0].origin_id == item.id and events[0].assignment_id == attempt_id
        assert events[0].status == "needs_review"
        scope = await timeline_scope(db, scene.actor, room_id=scene.room.id, authz=scene.authz)
        card = await project_supplement_review(db, scene.actor, scope, events[0])
        assert card is not None and card.status == "needs_review" and card.body is None
        page, through = await snapshot_page(
            db, scene.actor, scope, events[0].seq, limit=50, before=None, around=None
        )
        snapshot = snapshot_response(scene.actor, scope, page, through)
        assert [entry for entry in snapshot.items if entry.id == item.id] == [card]
        frames = await project_room_event(db, scene.actor, scope, events[0])
        group = encode_group(scene.actor, scope, events[0], frames)
        assert group and group.private and len(group.frames) == 2
        assert b'"needs_review"' in group.frames[0] and str(item.id).encode() in group.frames[0]
        assert b"Include the calendar" not in b"".join(group.frames)
        settled = await db.get_one(RoomSupplement, item.id)
        assert settled.review_required_at is not None and settled.dispatched_at is None
        assert list(
            await db.scalars(
                select(RoomAssignmentRun.run_id).where(RoomAssignmentRun.request_id == request_id)
            )
        ) == [run_id]
        root = await db.get_one(RoomRequest, request_id)
        assert (root.run_count, root.auto_run_streak) == before
