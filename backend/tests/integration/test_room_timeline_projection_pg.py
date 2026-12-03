"""Exercise snapshot/history ranking and the signed replay path as a PostgreSQL RLS reader."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import tenant_session
from app.models.room_journal import RoomEvent
from app.services.room_journal import snapshot_journal
from app.services.room_timeline_projection import (
    project_around,
    project_common_public_posts,
    project_room_event,
    project_timeline_page,
    timeline_scope,
)
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.test_room_journal_transactions import RoomOwner, _post
from tests.integration.test_room_journal_transactions import owner as owner

pytestmark = pytest.mark.integration


async def test_postgres_reader_ranks_signed_versions_and_anchors_across_pages(
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    context = owner.context
    async with tenant_session(context, maker=sessions) as db:
        oldest = await _post(db, owner, uuid4(), "Public first post")
        await db.commit()
    async with tenant_session(context, maker=sessions) as db:
        newest = await _post(db, owner, uuid4(), "Public last post")
        await db.commit()
    async with (
        tenant_session(context, maker=sessions) as db,
        snapshot_journal(db, context, room_id=owner.room_id) as horizon,
    ):
        scope = await timeline_scope(db, context, room_id=owner.room_id)
        first = await project_timeline_page(db, context, scope, through=horizon, limit=1)
        assert [message.id for message in first.messages] == [newest.message_id]
        assert first.next_before is not None
        older = await project_timeline_page(
            db, context, scope, through=horizon, before=first.next_before
        )
        assert [message.id for message in older.messages] == [oldest.message_id]
        assert older.next_after is not None
        forward = await project_timeline_page(
            db, context, scope, through=horizon, after=older.next_after, limit=1
        )
        assert [message.id for message in forward.messages] == [newest.message_id]
        assert forward.next_after is None and forward.next_before is not None
        near = await project_around(
            db, context, scope, through=horizon, message_id=oldest.message_id, limit=2
        )
        assert [message.id for message in near.messages] == [oldest.message_id, newest.message_id]
        event = await db.get_one(RoomEvent, newest.event_id)
        frames = await project_room_event(db, context, scope, event)
        assert [frame["type"] for frame in frames] == [
            "CUSTOM",
            "TEXT_MESSAGE_START",
            "TEXT_MESSAGE_CONTENT",
            "TEXT_MESSAGE_END",
        ]
        assert frames[2]["delta"] == "Public last post"
        group = await project_common_public_posts(db, [event], [(context, scope)])
        assert group == {event.id: [frames]}
