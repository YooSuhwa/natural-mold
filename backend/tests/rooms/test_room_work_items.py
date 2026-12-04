"""Counts, pagination and decision targets use the reader's current room projection."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.room_work import RoomTask
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_items import work_items
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_queue_units_and_private_decisions(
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
    for _ in range(2):
        db.add(
            RoomTask(
                id=uuid4(),
                request_id=rows.request.id,
                room_id=rows.room.id,
                tenant_id=rows.actor.tenant_id,
                org_id=rows.actor.org_id,
            )
        )
    rows.assignment.status, rows.assignment.wait_reason = "waiting", "result_unknown"
    await db.flush()
    for actor in (reader, rows.actor):
        scope = await timeline_scope(db, actor, room_id=rows.room.id, authz=service)
        waiting = await work_items(db, actor, scope, "waiting", 0, 5)
        assert waiting.total == 1
        assert [item.target_id for item in waiting.items] == [rows.assignment.id]
        assert waiting.items[0].detail_allowed == (actor == rows.actor)
        assert waiting.items[0].message_label == "Inspect the shared draft, revision 1."
        unassigned = await work_items(db, actor, scope, "unassigned", 0, 1)
        assert unassigned.total == 1
        assert [item.target_id for item in unassigned.items] == [rows.request.id]
        next_page = await work_items(db, actor, scope, "unassigned", 1, 1)
        assert next_page.total == 1
        assert not next_page.items
        choices = await work_items(db, actor, scope, "decisions", 0, 5)
        assert [(v.kind, v.target_id) for v in choices.items] == (
            [("result_unknown", rows.assignment.id)] if actor == rows.actor else []
        )
