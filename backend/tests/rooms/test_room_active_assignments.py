"""The office can recover active work outside the timeline window for each viewer."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.config import settings
from app.services.room_active_assignments import active_assignments
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_commands import submit_room_command
from app.services.room_timeline_scope import timeline_scope
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_result_publication import _envelope
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text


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
    for version in range(2, 53):
        await admit_room_execution_text(db, rows, version=version)
    for actor in (reader, rows.actor):
        scope = await timeline_scope(db, actor, room_id=rows.room.id, authz=service)
        [item] = (await active_assignments(db, actor, scope)).items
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
