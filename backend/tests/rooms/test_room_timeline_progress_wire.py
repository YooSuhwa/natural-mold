"""Room snapshots rank admitted progress by stream, and only its named detail emits it."""

from dataclasses import replace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.models.room_journal import RoomEvent
from app.schemas.room_timeline import RoomTimelineProgress, RoomTimelineSnapshot
from app.services import room_timeline_progress
from app.services.room_timeline_projection import project_room_event, project_timeline_page
from app.services.room_timeline_scope import RoomTimelineScope, timeline_scope
from app.services.room_timeline_snapshot import snapshot_response
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_timeline_assignment_projection import _event
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_progress_wire_requires_the_current_detail_and_respects_the_watermark(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db)
    await admit_room_execution_text(db, rows)
    service = direct_work_authz(rows.room, [rows.agent])
    actor = rows.actor
    summary = await timeline_scope(db, actor, room_id=rows.room.id, authz=service)
    detail = await timeline_scope(
        db, actor, room_id=rows.room.id, assignment_id=rows.assignment.id, authz=service
    )
    public_id = uuid4()
    seeds = [_event(rows, seq=2, ordinal=1, policy_version=summary.policy_version)]
    for version in (1, 2, 3):
        seeds.append(
            _event(
                rows,
                seq=version + 2,
                kind="progress.updated",
                origin_kind="progress",
                origin_id=public_id,
                ordinal=version,
                object_version=version,
                audience="requester",
                recipient_user_id=actor.user_id,
                policy_version=summary.policy_version,
                status=None,
            )
        )
    db.add_all(seeds)
    await db.flush()
    issued: list[int] = []
    prefixes = ("First", "First part", "First part complete")

    async def issued_prefix(
        session: AsyncSession, caller: OrgContext, scope: RoomTimelineScope, event: RoomEvent
    ) -> RoomTimelineProgress:
        assert session is db and caller == actor and scope.assignment_id == rows.assignment.id
        issued.append(event.object_version)
        return RoomTimelineProgress(
            id=public_id,
            assignment_id=rows.assignment.id,
            version=event.object_version,
            text=prefixes[event.object_version - 1],
        )

    # This wire test supplies the native issuer's admitted DTO. Raw trace text never enters it.
    monkeypatch.setattr(room_timeline_progress, "project_room_progress", issued_prefix)
    latest = seeds[-1]
    assert not await project_room_event(db, actor, summary, latest)
    assert not await project_room_event(db, actor, replace(detail, assignment_id=uuid4()), latest)
    assert not (await project_timeline_page(db, actor, summary, through=latest.seq)).progress
    assert not issued
    earlier = await project_timeline_page(db, actor, detail, through=4)
    assert [(item.id, item.version, item.text) for item in earlier.progress] == [
        (public_id, 2, prefixes[1])
    ]
    assert issued == [2]
    page = await project_timeline_page(db, actor, detail, through=5)
    snapshot = snapshot_response(actor, detail, page, 5).model_dump(mode="json", by_alias=True)
    [wire] = snapshot["progress"]
    assert wire == {
        "v": 1,
        "id": str(public_id),
        "assignmentId": str(rows.assignment.id),
        "version": 3,
        "text": prefixes[2],
    }
    assert await project_room_event(db, actor, detail, latest) == [
        {
            "type": "ACTIVITY_SNAPSHOT",
            "messageId": str(public_id),
            "activityType": "moldy.room.progress",
            "content": wire,
        }
    ]
    for wrong in (None, uuid4()):
        with pytest.raises(ValidationError):
            RoomTimelineSnapshot.model_validate({**snapshot, "assignmentId": wrong})
