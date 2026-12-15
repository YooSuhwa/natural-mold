"""The office can recover active work outside the timeline window for each viewer."""

from datetime import UTC, datetime
from itertools import product
from unittest.mock import AsyncMock
from uuid import uuid4, uuid5

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.config import settings
from app.models.room_journal import RoomEvent
from app.models.room_work_command import RoomWorkCommand
from app.schemas.room_authors import RoomTimelineAuthor
from app.schemas.room_timeline import RoomPeerExchange, RoomPlanProgress, RoomTimelineAssignment
from app.schemas.room_work_items import RoomActiveCollaboration
from app.services import room_active_assignments
from app.services.room_active_assignments import active_assignments
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_collaboration import plan_progress
from app.services.room_commands import submit_room_command
from app.services.room_timeline_assignments import project_assignment
from app.services.room_timeline_scope import RoomTimelineScope, timeline_scope
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_result_publication import _envelope
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_active_options_match_full_projection_without_computing_action_controls(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await seed_unit_room_execution(db, waiting_approval=True, identity_mode="per_user")
    await admit_room_execution_text(db, work)
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, work, reader)
    policy = direct_work_authz(
        work.room,
        [work.agent],
        extra=[(f"user:{reader.user_id}", "can_view", f"room:{work.room.id}")],
    )
    await bind_request_authz(policy)
    await project_room_statuses(db, work.actor, work.room.id)

    async def full(
        db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent, **_: object
    ) -> RoomTimelineAssignment | None:
        return await project_assignment(db, actor, scope, event)

    for actor in (work.actor, reader):
        scope = await timeline_scope(db, actor, room_id=work.room.id, authz=policy)
        for decisions, collaboration in product((False, True), repeat=2):
            with monkeypatch.context() as baseline:
                baseline.setattr(room_active_assignments, "project_assignment", full)
                expected = await active_assignments(
                    db,
                    actor,
                    scope,
                    include_decisions=decisions,
                    include_collaboration=collaboration,
                )
            with monkeypatch.context() as controls:
                unused = [
                    "room_result_projection.can_publish_assignment_result",
                    "room_file_publications.can_publish_assignment_file",
                    "room_followups.followup_placement",
                ]
                if not collaboration:
                    unused.extend(
                        (
                            "room_collaboration.plan_progress",
                            "room_handoffs.visible_handoff",
                            "room_peer_summary.peer_exchanges",
                        )
                    )
                for check in unused:
                    controls.setattr(
                        f"app.services.{check}", AsyncMock(side_effect=AssertionError(check))
                    )
                actual = await active_assignments(
                    db,
                    actor,
                    scope,
                    include_decisions=decisions,
                    include_collaboration=collaboration,
                )
            assert actual.model_dump_json(exclude_none=True) == expected.model_dump_json(
                exclude_none=True
            )
            [row] = actual.items
            assert row.detail_allowed == (actor == work.actor)


async def _add_contribution(db: AsyncSession, rows: ExecutionRows) -> None:
    request = rows.request
    request.plan_state = "running"
    request.routing_verdict = {
        "plan": {
            "product": "synthesis",
            "parallel": [{"agent_id": str(rows.agent.id), "purpose": "investigate"}],
            "following": [{"agent_id": str(uuid4()), "purpose": "aggregate"}],
        }
    }
    db.add(
        RoomWorkCommand(
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            room_id=rows.room.id,
            request_id=request.id,
            task_id=rows.task.id,
            actor_user_id=rows.actor.user_id,
            client_request_id=uuid5(request.id, "plan-step:0"),
            target_agent_id=rows.agent.id,
            result_assignment_id=rows.assignment.id,
            operation="reassign",
            status="applied",
            snapshot={"plan_step": 0},
        )
    )
    await db.flush()


async def test_live_plan_waits_for_each_contributors_own_preview(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    await _add_contribution(db, rows)
    request = rows.request
    assignment_id = rows.assignment.id
    for current in (None, str(assignment_id), str(uuid4())):
        request.routing_verdict = {
            **(request.routing_verdict or {}),
            "plan_run": {"awaiting_publication": current},
        }
        pending = await plan_progress(db, request, assignment_id, through_seq=5, can_publish=True)
        earlier = await plan_progress(db, request, assignment_id, through_seq=4, can_publish=False)
        card = await plan_progress(db, request, assignment_id)
        assert pending and pending.state == "awaiting_publication"
        assert earlier and earlier.state == "running"
        assert card and (card.state == "awaiting_publication") == (current == str(assignment_id))


async def test_active_work_outlives_the_timeline_window_and_withdrawn_label(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, waiting_approval=True, identity_mode="per_user")
    await admit_room_execution_text(db, rows)
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, reader)
    service = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[(f"user:{reader.user_id}", "can_view", f"room:{rows.room.id}")],
    )
    await bind_request_authz(service)
    await project_room_statuses(db, rows.actor, rows.room.id)
    await _add_contribution(db, rows)
    for version in range(2, 53):
        await admit_room_execution_text(db, rows, version=version)
    for actor in (reader, rows.actor):
        scope = await timeline_scope(db, actor, room_id=rows.room.id, authz=service)
        [item] = (await active_assignments(db, actor, scope)).items
        assert "collaboration" not in item.model_dump(exclude_none=True)
        [office] = (await active_assignments(db, actor, scope, include_collaboration=True)).items
        if actor == rows.actor:
            assert office.collaboration is not None
            assert office.collaboration.model_dump(
                mode="json", by_alias=True, exclude_none=True
            ) == {
                "requestId": str(rows.request.id),
                "planStep": {
                    "purpose": "investigate",
                    "output": "contribution",
                    "state": "running",
                },
            }
        else:
            assert office.collaboration is None
        assert (item.assignment_id, item.task_id, item.attempt_no, item.status) == (
            rows.assignment.id,
            rows.task.id,
            rows.assignment.attempt_no,
            "waiting",
        )
        assert item.assignee == scope.directory.author("agent", rows.agent.id)
        assert item.detail_allowed == (actor == rows.actor)
        assert item.wait_reason == ("approval" if actor == rows.actor else None)
        assert item.version > 0
        assert item.thread_id == rows.request.message_id
        assert item.message_label == "Inspect the shared draft, revision 52."

    await db.commit()
    command = _envelope(
        rows.room.id,
        {
            "operation": "room_delete",
            "clientRequestId": str(uuid4()),
            "messageId": str(rows.request.message_id),
            "expectedVersion": 52,
        },
    )
    await submit_room_command(db, rows.actor, service, rows.room.id, command)
    for actor in (reader, rows.actor):
        scope = await timeline_scope(db, actor, room_id=rows.room.id, authz=service)
        [item] = (await active_assignments(db, actor, scope)).items
        assert item.status == "waiting"
        assert (item.message_label, item.thread_id, item.wait_reason) == (None, None, None)
        assert not item.detail_allowed
    rows.assignment.status = "completed"
    await db.flush()
    assert not (await active_assignments(db, actor, scope)).items


def test_office_keeps_a_projected_public_peer_without_copying_either_message() -> None:
    author = RoomTimelineAuthor(kind="agent", id=uuid4(), display_name="Researcher")
    peer = RoomPeerExchange(
        id=uuid4(),
        recipient=author,
        asked_at=datetime.now(UTC),
        replied=True,
        question="Requester-only question",
        reply="Requester-only answer",
    )
    work = RoomTimelineAssignment(
        id=uuid4(),
        task_id=uuid4(),
        message_id=uuid4(),
        request_id=uuid4(),
        attempt_no=1,
        version=1,
        status="running",
        assignee=author,
        peer_exchanges=[peer],
        plan_step=RoomPlanProgress(purpose="aggregate", output="final", state="running"),
        detail_allowed=False,
    )
    office = RoomActiveCollaboration.from_assignment(work)
    assert office is not None
    body = office.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert body["requestId"] == str(work.request_id)
    assert "planStep" not in body
    [visible] = body["peerExchanges"]
    assert visible["id"] == str(peer.id) and visible["recipient"]["id"] == str(author.id)
    assert "question" not in visible and "reply" not in visible
    assert "Requester-only" not in str(body)
    assert peer.question and peer.reply
