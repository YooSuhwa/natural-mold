"""A shared Room stream can serve members with independent posting rights."""

import time
from contextlib import ExitStack
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.models.user import User
from app.services import room_timeline_audience
from app.services.room_timeline_audience import DENIED, RESET, RoomTimelineAudience, TimelineViewer
from app.services.room_timeline_scope import timeline_scope
from app.services.room_timeline_stream import RoomStreamKey, RoomStreamMember
from app.services.room_timeline_stream_capacity import RoomStreamCapacity
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_work_audience import add_reader


async def test_read_only_and_writable_members_share_frames_until_their_own_grant_changes(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)
    rows = await seed_unit_room_execution(db)
    user = await db.get_one(User, rows.actor.user_id)
    writer = replace(rows.actor, is_super_user=user.is_super_user)
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, reader)
    await db.commit()

    room = rows.room
    reader_view = (f"user:{reader.user_id}", "can_view", f"room:{room.id}")
    reader_post = (f"user:{reader.user_id}", "can_post", f"room:{room.id}")
    service = direct_work_authz(room, [], extra=[reader_view])
    monkeypatch.setattr(room_timeline_audience, "current_authz", lambda: service)
    writer_scope = await timeline_scope(db, writer, room_id=room.id, authz=service)
    reader_scope = await timeline_scope(db, reader, room_id=room.id, authz=service)
    assert writer_scope.writable and not reader_scope.writable
    await db.commit()

    audience = RoomTimelineAudience(RoomStreamCapacity())
    key = RoomStreamKey(writer.tenant_id, writer.org_id, room.id)
    writer_member = RoomStreamMember(uuid4(), writer.user_id)
    reader_member = RoomStreamMember(uuid4(), reader.user_id)
    members = [writer_member, reader_member]
    with ExitStack() as stack:
        for member, actor, scope in (
            (writer_member, writer, writer_scope),
            (reader_member, reader, reader_scope),
        ):
            viewer = TimelineViewer(actor, scope, int(time.time()) + 60, None)
            stack.enter_context(audience.register(member, viewer))
        expected = {writer_member.subscription_id: None, reader_member.subscription_id: None}
        assert await audience.batch(key, members) == expected

        service = direct_work_authz(room, [], extra=[reader_view, reader_post])
        assert await audience.batch(key, members) == {
            **expected,
            reader_member.subscription_id: RESET,
        }

        service = direct_work_authz(room, [])
        assert await audience.batch(key, members) == {
            **expected,
            reader_member.subscription_id: DENIED,
        }
