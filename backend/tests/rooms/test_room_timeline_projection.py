"""Read exactly the same public revisions over POST/event, history, and bootstrap."""

import json
from dataclasses import replace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sql_event
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.room_journal import RoomEvent
from app.services.room_timeline_projection import (
    project_around,
    project_room_event,
    project_timeline_page,
)
from tests.authz.d04_support import AuthzSwitch, authz
from tests.rooms.management_api_fixture import member
from tests.rooms.test_room_message_commands import RoomWriter
from tests.rooms.test_room_timeline_messages import _event, _viewer, writer

__all__ = ["authz", "member", "writer"]


async def test_snapshot_reads_a_page_of_public_posts_with_two_selects(
    db: AsyncSession, writer: RoomWriter
) -> None:
    posts = [await writer.accept("room_post", text=f"Public update {i}") for i in range(8)]
    actor, scope = await _viewer(db, writer)
    selects = Mock(return_value=None)
    engine = db.get_bind()
    sql_event.listen(engine, "before_cursor_execute", selects)
    try:
        page = await project_timeline_page(db, actor, scope, through=8, limit=5)
    finally:
        sql_event.remove(engine, "before_cursor_execute", selects)
    assert [str(message.id) for message in page.messages] == [p["messageId"] for p in posts[-5:]]
    assert page.next_before is not None
    assert selects.call_count == 2


async def test_page_and_around_use_visible_stable_positions_after_edits(
    db: AsyncSession,
    writer: RoomWriter,
) -> None:
    posts = [await writer.accept("room_post", text=f"Public note {i}") for i in range(5)]
    mid = UUID(posts[2]["messageId"])
    await writer.accept(
        "room_edit", messageId=posts[0]["messageId"], expectedVersion=1, text="Edited first note"
    )
    actor, scope = await _viewer(db, writer)
    ids = [UUID(post["messageId"]) for post in posts]
    first = await project_timeline_page(db, actor, scope, through=6, limit=2)
    assert [m.id for m in first.messages] == ids[-2:]
    assert first.next_before is not None
    second = await project_timeline_page(
        db, actor, scope, through=6, before=first.next_before, limit=2
    )
    assert [m.id for m in second.messages] == ids[1:3] and second.next_before is not None
    last = await project_timeline_page(
        db, actor, scope, through=6, before=second.next_before, limit=2
    )
    assert [(m.id, m.version, m.body) for m in last.messages] == [(ids[0], 2, "Edited first note")]
    assert last.next_before is None
    around = await project_around(db, actor, scope, through=6, message_id=mid, limit=3)
    assert [m.id for m in around.messages] == ids[1:4]
    with pytest.raises(AppError) as missing:
        await project_around(db, actor, scope, through=6, message_id=uuid4(), limit=3)
    assert missing.value.status == 404
    wrong = OrgContext(user_id=uuid4(), org_id=actor.org_id, tenant_id=actor.tenant_id)
    with pytest.raises(AppError) as refused:
        await project_timeline_page(db, wrong, scope, through=6)
    assert refused.value.status == 404
    # A guessed or not-yet-published assignment cannot return a detail bootstrap.
    with pytest.raises(AppError) as no_card:
        await project_timeline_page(db, actor, replace(scope, assignment_id=uuid4()), through=6)
    assert no_card.value.status == missing.value.status


async def test_post_wire_is_atomic_and_deleted_text_is_absent_from_every_read_path(
    db: AsyncSession, writer: RoomWriter
) -> None:
    admitted = await writer.accept("room_post", text="Public room post")
    actor, scope = await _viewer(db, writer)
    current = await _event(db, admitted["messageId"])
    posted = await project_room_event(db, actor, scope, current)
    assert [frame["type"] for frame in posted] == [
        "CUSTOM",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
    ]
    assert posted[0]["name"] == "moldy.room.message" and posted[2]["delta"] == "Public room post"
    assert all(frame["messageId"] == admitted["messageId"] for frame in posted[1:])
    assert not any(s in json.dumps(posted) for s in ("originId", "ordinal", "seq", str(current.id)))
    await writer.accept("room_delete", messageId=admitted["messageId"], expectedVersion=1)
    assert not await project_room_event(db, actor, scope, current)
    latest = await _event(db, admitted["messageId"], 2)
    after = await project_room_event(db, actor, scope, latest)
    assert len(after) == 1 and after[0]["name"] == "moldy.room.message"
    page = await project_timeline_page(db, actor, scope, through=latest.seq)
    assert len(page.messages) == 1 and page.messages[0].state == "deleted"
    before = await project_timeline_page(db, actor, scope, through=current.seq)
    assert before.messages == []
    assert "Public room post" not in json.dumps(after)
    assert await db.scalar(select(RoomEvent.id).where(RoomEvent.id == latest.id))


def test_actionable_answers_are_bound_to_the_matching_pending_assignment_detail() -> None:
    from pydantic import ValidationError

    from app.schemas.room_timeline import (
        RoomTimelineItem,
        RoomTimelineSnapshot,
        RoomTimelineTextAnswer,
    )

    assignment = uuid4()
    answer = RoomTimelineTextAnswer(prompt="Which section?", answer_token="a" * 64)
    item = RoomTimelineItem(
        id=uuid4(),
        kind="wait",
        assignment_id=assignment,
        version=1,
        status="pending",
        wait_reason="question",
        answer=answer,
    )
    for other in (None, uuid4()):
        with pytest.raises(ValidationError):
            RoomTimelineSnapshot(
                room_id=uuid4(),
                assignment_id=other,
                messages=[],
                items=[item],
                assignments=[],
                participants=[],
                cursor="cursor",
            )
    with pytest.raises(ValidationError):
        RoomTimelineItem.model_validate({**item.model_dump(), "status": "answered"})
    with pytest.raises(ValidationError):
        RoomTimelineItem.model_validate({**item.model_dump(), "wait_reason": "connection"})
    detail = RoomTimelineSnapshot(
        room_id=uuid4(),
        assignment_id=assignment,
        messages=[],
        items=[item],
        assignments=[],
        participants=[],
        cursor="cursor",
    )
    assert detail.items[0].answer == answer


async def test_common_posts_preserve_each_viewers_frames_and_never_coalesce_nonplain_sources(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
    from app.config import settings
    from app.models.room import Room
    from app.services.room_timeline_projection import project_common_public_posts, timeline_scope
    from tests.authz.d04_support import OTHER_USER_ID
    from tests.authz.unit_scope_fixture import unit_context
    from tests.rooms.test_room_message_commands import _manager_room

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    writer = await _manager_room(client, db, authz)
    room = await db.get_one(Room, UUID(writer.room))
    assert room.user_id is not None
    owner, peer = unit_context(room.user_id), unit_context(OTHER_USER_ID)
    service = authz.use(
        frozenset(
            (f"user:{person.user_id}", verb, f"room:{room.id}")
            for person in (owner, peer)
            for verb in ("can_view", "can_post", "can_moderate")
        )
    )
    post = await writer.accept("room_post", text="An admitted public message.")
    reply = await writer.accept(
        "room_post", text="Check the context", replyToMessageId=post["messageId"]
    )
    post_event, reply_event = (
        await _event(db, post["messageId"]),
        await _event(db, reply["messageId"]),
    )
    viewers = [
        (person, await timeline_scope(db, person, room_id=room.id, authz=service))
        for person in (owner, peer)
    ]
    expected = [
        await project_room_event(db, person, access, post_event) for person, access in viewers
    ]
    assert expected[0] != expected[1]
    assert await project_common_public_posts(db, [post_event, reply_event], viewers) == {
        post_event.id: expected
    }
    from unittest.mock import AsyncMock

    from app.services import room_timeline_messages

    render = AsyncMock(wraps=room_timeline_messages.render_group_public_post)
    monkeypatch.setattr(room_timeline_messages, "render_group_public_post", render)
    tabs = [*viewers, viewers[0], viewers[1]]
    assert await project_common_public_posts(db, [post_event], tabs) == {
        post_event.id: expected + expected
    }
    assert render.await_count == 2
    token = set_run_secrets(["An admitted public message."])
    try:
        assert not await project_common_public_posts(db, [post_event], viewers)
    finally:
        reset_run_secrets(token)
    await writer.accept("room_delete", messageId=post["messageId"], expectedVersion=1)
    assert not await project_common_public_posts(db, [post_event], viewers)
