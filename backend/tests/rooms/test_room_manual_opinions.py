"""An unresolved Room message can be assigned to multiple contributors exactly once."""

from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.models.notification import Notification
from app.models.room import Room
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.services import room_collaboration_recovery as recovery
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_collaboration import planned_step
from app.services.room_collaboration_recovery import advance_plan
from app.services.room_timeline_assignments import project_assignment
from app.services.room_timeline_projection import project_room_event
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_items import work_items
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_retry_versions import _send, scene

__all__ = ["scene"]


async def _request(
    client: AsyncClient, work: DirectWork
) -> tuple[dict[str, object], dict[str, object]]:
    post = await _send(
        client,
        work,
        "room_post",
        uuid4(),
        text="Should we buy three more pots? Give two independent opinions.",
        requestAgent=True,
    )
    assert "taskId" in post, post
    return post, {
        "taskId": post["taskId"],
        "expectedAssignmentId": None,
        "agentId": str(work.agents[0].id),
        "opinionPeerIds": [str(work.agents[1].id)],
    }


async def test_two_choices_keep_the_original_and_start_one_plan(
    client: AsyncClient, scene: DirectWork
) -> None:
    post, args = await _request(client, scene)
    request_id = UUID(str(post["requestId"]))
    async with TestSession() as db:
        scope = await timeline_scope(db, scene.actor, room_id=scene.room.id, authz=scene.authz)
        page = await work_items(db, scene.actor, scope, "unassigned", 0, 20)
        row = next(item for item in page.items if item.target_id == request_id)
        assert row.routing_choices and row.routing_choices.can_request_opinions
    key = uuid4()
    ack = await _send(client, scene, "room_assign", key, **args)
    assert ack.get("workStatus") == "waiting", ack
    assert await _send(client, scene, "room_assign", key, **args) == ack
    assert await _send(client, scene, "room_assign", uuid4(), **args) == {"http": 409}
    single = {k: v for k, v in args.items() if k != "opinionPeerIds"}
    assert await _send(client, scene, "room_assign", uuid4(), **single) == {"http": 409}
    assert await _send(
        client, scene, "room_close_request", uuid4(), taskId=args["taskId"], decision="dismiss"
    ) == {"http": 409}
    async with TestSession() as db:
        request = await db.get_one(RoomRequest, request_id)
        assert request.plan_state == "running"
        assert request.routing_verdict and not request.routing_verdict["plan_run"]["automatic"]
        for _ in range(2):
            await advance_plan(db, scene.actor, scene.room.id, request_id)
            await db.commit()
        attempts = list(
            await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request_id))
        )
        assert len(attempts) == 2
        assert {row.agent_id for row in attempts} == {a.id for a in scene.agents}
        for attempt in attempts:
            step = await planned_step(db, request_id, attempt.id)
            assert step and step.agent_id == attempt.agent_id and step.purpose == "opinion"
            assert str(attempt.input_message_id) == post["messageId"]
            assert attempt.input_version == 1


@pytest.mark.parametrize("terminal", ["completed", "stopped"])
async def test_plan_settles_on_the_open_timeline_once_and_only_for_the_requester(
    client: AsyncClient, scene: DirectWork, monkeypatch: pytest.MonkeyPatch, terminal: str
) -> None:
    monkeypatch.setattr(recovery, "platform_session", lambda _: TestSession())
    monkeypatch.setattr(recovery, "tenant_session", lambda _: TestSession())
    post, args = await _request(client, scene)
    request_id = UUID(str(post["requestId"]))
    await _send(client, scene, "room_assign", uuid4(), **args)
    actor, room_id = scene.actor, scene.room.id
    async with TestSession() as db:
        for _ in range(2):
            await advance_plan(db, actor, room_id, request_id)
            await db.commit()
        attempts = list(
            await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request_id))
        )
        assert len(attempts) == 2
        for attempt in attempts:
            attempt.status, attempt.wait_reason = "completed", None
        await db.commit()
        assert await project_room_statuses(db, actor, room_id) > 0
        await db.commit()
        events = select(RoomEvent).where(
            RoomEvent.request_id == request_id, RoomEvent.kind == "assignment.status"
        )
        last = (await db.scalars(events.order_by(RoomEvent.seq.desc()))).first()
        assert last and last.status == "completed"
        scope = await timeline_scope(db, actor, room_id=room_id, authz=scene.authz)
        before = await project_assignment(db, actor, scope, last)
        assert before and before.plan_step and before.plan_step.state == "running"
        queued = await project_room_event(db, actor, scope, last)
        assert queued
        notices = select(Notification.id).where(
            Notification.user_id == actor.user_id, Notification.kind == "room.completed"
        )
        original = set(await db.scalars(notices))
        assert len(original) == 2
        if terminal == "stopped":
            room = await db.get_one(Room, room_id)
            room.work_generation += 1
        await db.commit()
        assert await recovery.recover_collaboration_plans() == 1
        request = await db.get_one(RoomRequest, request_id, populate_existing=True)
        assert request.plan_state == terminal
        assert await project_room_statuses(db, actor, room_id) == 2
        assert set(await db.scalars(notices)) == original
        if terminal == "completed":
            # A plan can settle between the two checks of an individual
            # completion. The next requester updates announce settlement.
            assert await project_room_event(db, actor, scope, last) == queued
            latest = await project_assignment(db, actor, scope, last)
            assert latest and latest.plan_step and latest.plan_step.state == terminal
        updates = list(await db.scalars(events.where(RoomEvent.seq > last.seq)))
        assert {event.assignment_id for event in updates} == {attempt.id for attempt in attempts}
        for event in updates:
            assert event.audience == "requester" and event.recipient_user_id == actor.user_id
            after = await project_assignment(db, actor, scope, event)
            assert after and after.plan_step and after.plan_step.state == terminal
            assert after.status == "completed"
            fresh = await project_room_event(db, actor, scope, event)
            content = fresh[0]["content"]
            assert isinstance(content, dict) and content["planStep"]["state"] == terminal
        await db.commit()
        assert await recovery.recover_collaboration_plans() == 0
        assert await project_room_statuses(db, actor, room_id) == 0


@pytest.mark.parametrize(
    "invalid",
    ["empty", "self", "duplicate", "too_many", "plan_token", "replacement", "mixed_purpose"],
)
async def test_conflicting_opinion_controls_rejected(
    client: AsyncClient, scene: DirectWork, invalid: str
) -> None:
    _, args = await _request(client, scene)
    extra = {
        "empty": {"opinionPeerIds": []},
        "self": {"opinionPeerIds": [args["agentId"]]},
        "duplicate": {"opinionPeerIds": [str(scene.agents[1].id)] * 2},
        "too_many": {"opinionPeerIds": [str(uuid4()) for _ in range(8)]},
        "plan_token": {"planToken": "f" * 64},
        "replacement": {"expectedAssignmentId": str(uuid4())},
        "mixed_purpose": {"handoff": {"purpose": "draft", "resultId": str(uuid4()), "version": 1}},
    }[invalid]
    assert await _send(client, scene, "room_assign", uuid4(), **{**args, **extra}) == {"http": 422}


@pytest.mark.parametrize("reason", ["unknown", "dismissed", "edited"])
async def test_no_partial_work_for_an_invalid_or_stale_selection(
    client: AsyncClient, scene: DirectWork, reason: str
) -> None:
    post, args = await _request(client, scene)
    if reason == "unknown":
        args["opinionPeerIds"] = [str(scene.agents[1].id), str(uuid4())]
    elif reason == "dismissed":
        closed = await _send(
            client, scene, "room_close_request", uuid4(), taskId=args["taskId"], decision="dismiss"
        )
        assert closed.get("requestId") == post["requestId"]
    else:
        edited = await _send(
            client,
            scene,
            "room_edit",
            uuid4(),
            messageId=post["messageId"],
            expectedVersion=1,
            text="Changed request",
        )
        assert edited.get("messageVersion") == 2, edited
    expected = 404 if reason == "unknown" else 409
    assert await _send(client, scene, "room_assign", uuid4(), **args) == {"http": expected}
    async with TestSession() as db:
        request = await db.get_one(RoomRequest, UUID(str(post["requestId"])))
        assert request.plan_state is None
        assert not await db.scalar(
            select(RoomAssignment.id).where(RoomAssignment.request_id == request.id)
        )
        tasks = list(await db.scalars(select(RoomTask.id).where(RoomTask.request_id == request.id)))
        assert tasks == [UUID(str(post["taskId"]))]
