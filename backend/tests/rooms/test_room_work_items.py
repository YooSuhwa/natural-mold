"""Counts, pagination and decision targets use the reader's current room projection."""

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.auth.jwt import create_access_token
from app.config import settings
from app.models.room_work import RoomTask
from app.schemas.room_work_items import RoomWorkItem, WorkKind
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_items import work_items
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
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


async def test_approval_filter_precedes_count_deduplication_and_pagination_over_http(
    db: AsyncSession, raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    await admit_room_execution_text(db, rows)
    await project_room_statuses(db, rows.actor, rows.room.id)
    await db.commit()
    raw_client.cookies.set(settings.cookie_name_access, create_access_token(rows.actor.user_id))
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(rows.actor.org_id))

    def item(kind: WorkKind, target: UUID) -> RoomWorkItem:
        return RoomWorkItem(
            kind=kind,
            target_id=target,
            thread_id=rows.request.message_id,
            message_label="Review",
            message_id=rows.request.message_id,
            request_id=rows.request.id,
            task_id=rows.task.id,
            assignment_id=rows.assignment.id,
            detail_allowed=True,
        )

    # Exercise the HTTP/SQL page contract independently of the expensive physical
    # checkpoint proofs covered by the clock inbox and the real-room acceptance run.
    others = [item("question", uuid4()) for _ in range(50)]
    approvals = [item("approval", uuid4()) for _ in range(8)]
    duplicate = approvals[1].model_copy(update={"message_label": "duplicate"})
    projected = AsyncMock(return_value=[*others, *approvals, duplicate])
    monkeypatch.setattr("app.services.room_work_items._task_items", projected)

    path = f"/api/rooms/{rows.room.id}/work-items"
    group_only = await raw_client.get(path, params={"group": "decisions"})
    assert group_only.status_code == 200, group_only.text
    assert group_only.json()["total"] == 58
    assert [row["target_id"] for row in group_only.json()["items"]] == [
        str(other.target_id) for other in others
    ]
    for offset in (0, 6, 8):
        page = await raw_client.get(
            path, params={"group": "decisions", "kind": "approval", "offset": offset, "limit": 6}
        )
        assert page.status_code == 200, page.text
        assert page.headers["cache-control"] == "private, no-store"
        assert page.json()["total"] == 8
        assert page.json()["items"] == [
            i.model_dump(mode="json") for i in approvals[offset : offset + 6]
        ]
    projected.return_value = [*others, *approvals[1:], duplicate]
    refreshed = await raw_client.get(
        path, params={"group": "decisions", "kind": "approval", "offset": 6, "limit": 6}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["total"] == 7
    assert [i["target_id"] for i in refreshed.json()["items"]] == [str(approvals[-1].target_id)]
