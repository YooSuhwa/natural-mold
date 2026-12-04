"""A returning member keeps public history without reclaiming their old attribution."""

from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.service import AuthzService
from app.config import settings
from app.models.authz import ResourceGrant
from app.models.organization_group import Group, GroupMember
from app.models.room import Room
from app.models.user import User
from app.services.room_membership import confirm_room_members, reconcile_room_members
from app.services.room_timeline_messages import (
    prepare_group_public_posts,
    project_message,
    render_group_public_post,
)
from app.services.room_timeline_roster_guard import room_roster_hint
from app.services.room_timeline_scope import timeline_scope
from app.services.room_timeline_stream import RoomStreamKey
from tests.authz.d04_support import OTHER_USER_ID, AuthzSwitch, authz
from tests.authz.h01_support import acting_as
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import make_direct_work
from tests.rooms.member_period_fixture import periods
from tests.rooms.test_room_message_commands import RoomWriter
from tests.rooms.test_room_timeline_messages import _event

__all__ = ["authz"]


def _grant(room: Room, kind: str, subject: UUID) -> ResourceGrant:
    return ResourceGrant(
        org_id=room.org_id,
        tenant_id=room.tenant_id,
        resource_type="room",
        resource_id=room.id,
        relation="member",
        principal_type=kind,
        principal_id=subject,
    )


async def _settle(db: AsyncSession, room: Room, authz: AuthzService) -> None:
    await reconcile_room_members(db, room, authz=authz)
    assert await confirm_room_members(db, room, authz)
    await db.commit()


async def test_public_post_attribution_ends_with_its_writers_membership_period(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    authz: AuthzSwitch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db, agent_count=0)
    room = work.room
    author = unit_context(OTHER_USER_ID)
    profile = await db.get_one(User, author.user_id)
    profile.display_name = "룸 작성자"
    profile.avatar_mode = "image"
    profile.avatar_image_path = "fixture-avatar.webp"
    group = Group(org_id=room.org_id, tenant_id=room.tenant_id, name="Project members")
    db.add(group)
    await db.flush()
    group_subject = {
        "org_id": room.org_id,
        "tenant_id": room.tenant_id,
        "group_id": group.id,
        "user_id": author.user_id,
    }
    membership = GroupMember(**group_subject)
    db.add(membership)
    direct = _grant(room, "user", author.user_id)
    shared = _grant(room, "group", group.id)
    db.add_all([direct, shared])
    service = authz.use(
        frozenset(
            (f"user:{person.user_id}", relation, f"room:{room.id}")
            for person in (author, work.actor)
            for relation in ("can_view", "can_post")
        )
    )
    await _settle(db, room, service)
    [original_period] = await periods(room, author.user_id)
    assert len(original_period.confirmed_sources or {}) == 2
    writer = RoomWriter(client, str(room.id))
    with acting_as(test_app, author.user_id):
        first = await writer.accept("room_post", text="Public notes from the first meeting.")
    event = await _event(db, first["messageId"])

    # The group still covers the writer after the direct grant ends.
    direct.state = "revoked"
    await _settle(db, room, service)
    [continuous] = await periods(room, author.user_id)
    assert continuous.id == original_period.id and continuous.ended_at is None
    owner_before = await timeline_scope(db, work.actor, room_id=room.id, authz=service)
    key = RoomStreamKey(room.tenant_id, room.org_id, room.id)
    hint_before = await room_roster_hint(db, key, multiplayer=True)
    assert hint_before is not None
    for viewer in (author, work.actor):
        scope = await timeline_scope(db, viewer, room_id=room.id, authz=service)
        message = await project_message(db, viewer, scope, event)
        assert message is not None
        assert message.author.id == author.user_id and message.author.display_name == "룸 작성자"
        assert message.author.avatar_ref and message.author.is_self == (viewer == author)
        assert (message.can_edit, message.can_delete) == ((viewer == author), (viewer == author))

    await db.delete(membership)
    await _settle(db, room, service)
    [ended] = await periods(room, author.user_id)
    assert ended.ended_at is not None
    absent = await timeline_scope(db, work.actor, room_id=room.id, authz=service)
    retained = await project_message(db, work.actor, absent, event)
    assert retained is not None and retained.author.kind == "anonymous"

    # The very same group grant admits the returning user, so only their period changed.
    db.add(GroupMember(**group_subject))
    await _settle(db, room, service)
    closed, new_period = await periods(room, author.user_id)
    assert closed.id == original_period.id and new_period.id != closed.id
    assert closed.ended_at is not None and new_period.ended_at is None
    owner_after = await timeline_scope(db, work.actor, room_id=room.id, authz=service)
    assert owner_before.directory.roster == owner_after.directory.roster
    assert owner_before.visibility_digest != owner_after.visibility_digest
    hint_after = await room_roster_hint(db, key, multiplayer=True)
    assert hint_after is not None and hint_after != hint_before
    with acting_as(test_app, author.user_id):
        second = await writer.accept("room_post", text="Notes from the next meeting.")
    latest = await _event(db, second["messageId"])
    shared_posts = await prepare_group_public_posts(
        db, work.actor, owner_after, [event.id, latest.id]
    )
    assert set(shared_posts) == {event.id, latest.id}
    for viewer in (author, work.actor):
        scope = await timeline_scope(db, viewer, room_id=room.id, authz=service)
        old = await project_message(db, viewer, scope, event)
        assert old is not None and old.body == "Public notes from the first meeting."
        assert old.author.model_dump(by_alias=True, exclude_none=True) == {
            "kind": "anonymous",
            "v": 1,
            "isSelf": False,
        }
        assert not old.can_edit and not old.can_delete
        assert await render_group_public_post(viewer, scope, shared_posts[event.id]) == old
        new = await project_message(db, viewer, scope, latest)
        assert new is not None and new.body == "Notes from the next meeting."
        assert new.author.id == author.user_id and new.author.display_name == "룸 작성자"
        assert new.author.avatar_ref and new.author.is_self == (viewer == author)
        assert (new.can_edit, new.can_delete) == ((viewer == author), (viewer == author))
        assert await render_group_public_post(viewer, scope, shared_posts[latest.id]) == new
