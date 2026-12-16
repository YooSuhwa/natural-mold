"""Signed Room posts, structured reply references and body-free withdrawals on timeline reads."""

from dataclasses import replace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sql_event
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.authz.org_context import OrgContext
from app.config import settings
from app.models.organization import Tenant
from app.models.room import Room
from app.models.room_file import RoomMessageFileOutput
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomMessage
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.room_timeline_messages import (
    load_current_room_message_source,
    prepare_group_public_posts,
    project_message,
    public_room_message_slot,
    render_group_public_post,
)
from app.services.room_timeline_scope import RoomTimelineScope, timeline_scope
from app.services.tenants.versioning import bump_timestamp
from tests.conftest import AuthSession
from tests.rooms.management_api_fixture import member
from tests.rooms.test_room_message_commands import RoomWriter, new_room

__all__ = ["member"]


@pytest.fixture
async def writer(
    raw_client: AsyncClient,
    member: AuthSession,
    monkeypatch: pytest.MonkeyPatch,
) -> RoomWriter:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    return RoomWriter(raw_client, await new_room(raw_client, member), member)


async def _viewer(db: AsyncSession, writer: RoomWriter) -> tuple[OrgContext, RoomTimelineScope]:
    room = await db.get_one(Room, UUID(writer.room))
    assert room.user_id is not None
    actor = OrgContext(org_id=room.org_id, tenant_id=room.tenant_id, user_id=room.user_id)
    return actor, await timeline_scope(db, actor, room_id=room.id)


async def _event(db: AsyncSession, message_id: str, version: int = 1) -> RoomEvent:
    return (
        await db.scalars(
            select(RoomEvent).where(
                RoomEvent.message_id == UUID(message_id),
                RoomEvent.message_version == version,
                RoomEvent.kind.in_(
                    ("message.posted", "message.edited", "message.deleted", "message.hidden")
                ),
            )
        )
    ).one()


async def test_admitted_posts_show_self_and_exact_reply_after_redaction(
    db: AsyncSession,
    writer: RoomWriter,
    member: AuthSession,
) -> None:
    user_id = member.body["user"]["id"]
    root = await writer.accept(
        "room_post",
        text="First post with a selected recipient.",
        recipientIds=[{"kind": "user", "id": user_id}],
    )
    reply = await writer.accept(
        "room_post", text="Quoted @user with no recipient chip.", replyToMessageId=root["messageId"]
    )
    actor, scope = await _viewer(db, writer)
    original_event = await _event(db, root["messageId"])
    original = await project_message(db, actor, scope, original_event)
    assert original is not None
    assert original.id == original.thread_id == UUID(root["messageId"])
    assert original.author.is_self and original.author.id == actor.user_id
    assert original.can_edit and original.can_delete and not original.can_hide
    assert [person.id for person in original.mentions] == [actor.user_id]
    response = await project_message(db, actor, scope, await _event(db, reply["messageId"]))
    assert response is not None and response.reply_to_id == response.thread_id == original.id
    assert not response.mentions

    await writer.accept(
        "room_edit", messageId=root["messageId"], expectedVersion=1, text="Updated first post."
    )
    assert await project_message(db, actor, scope, original_event) is None
    edited = await project_message(db, actor, scope, await _event(db, root["messageId"], 2))
    assert edited is not None and edited.state == "edited"
    assert edited.created_at == original.created_at and edited.body == "Updated first post."
    assert edited.mentions == original.mentions
    await writer.accept("room_delete", messageId=root["messageId"], expectedVersion=2)
    tombstone_event = await _event(db, root["messageId"], 3)
    tombstone = await project_message(db, actor, scope, tombstone_event)
    assert tombstone is not None and tombstone.state == "deleted"
    assert tombstone.body is None and tombstone.author.id is None and not tombstone.mentions
    assert not any((tombstone.can_edit, tombstone.can_delete, tombstone.can_hide))
    post_id = UUID(root["messageId"])
    withdrawn = await load_current_room_message_source(
        db,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=scope.room_id,
        message_id=post_id,
    )
    assert withdrawn is not None and withdrawn.body is None
    assert "body" in inspect(withdrawn.message).unloaded
    assert await public_room_message_slot(
        db, actor, room_id=scope.room_id, message_id=post_id, policy=scope.policy
    ) == (3, "deleted")
    assert (
        await public_room_message_slot(
            db,
            actor,
            room_id=scope.room_id,
            message_id=post_id,
            policy=scope.policy,
            assignment_id=uuid4(),
        )
        is None
    )
    command = await db.get_one(RoomCommandReceipt, tombstone_event.origin_id)
    valid_digest = command.request_digest
    command.request_digest = "0" * 64
    await db.flush()
    assert await project_message(db, actor, scope, tombstone_event) is None

    command.request_digest = valid_digest
    post_command = await db.get_one(RoomCommandReceipt, original_event.origin_id)
    post_command.result = None
    await db.flush()
    assert await project_message(db, actor, scope, tombstone_event) is None
    assert (
        await public_room_message_slot(
            db, actor, room_id=scope.room_id, message_id=post_id, policy=scope.policy
        )
        is None
    )


async def test_wrong_origin_stale_scope_and_substituted_data_never_form_a_public_message(
    db: AsyncSession,
    writer: RoomWriter,
) -> None:
    root = await writer.accept("room_post", text="The checked public body.")
    wrapped = await writer.accept("room_post", text="A reply.", replyToMessageId=root["messageId"])
    actor, scope = await _viewer(db, writer)
    event = await _event(db, root["messageId"])
    reply_event = await _event(db, wrapped["messageId"])
    invalid = RoomEvent(
        id=event.id,
        room_id=scope.room_id,
        org_id=scope.org_id,
        tenant_id=scope.tenant_id,
        message_id=event.message_id,
        message_version=1,
        origin_kind="command",
        origin_id=uuid4(),
        audience="room",
        kind="message.posted",
    )
    assert await project_message(db, actor, scope, invalid) is None
    assert await project_message(db, actor, replace(scope, assignment_id=uuid4()), event) is None
    version = (
        await db.scalars(
            select(RoomMessageVersion).where(
                RoomMessageVersion.message_id == UUID(root["messageId"])
            )
        )
    ).one()
    version.body = "Substituted after admission."
    await db.flush()
    assert await project_message(db, actor, scope, event) is None
    reply = await project_message(db, actor, scope, reply_event)
    assert reply is not None and reply.reply_to_id is None and reply.thread_id == reply.id

    version.body = "The checked public body."
    version.mentioned_user_ids = [str(actor.user_id)]
    await db.flush()
    assert await project_message(db, actor, scope, event) is None
    version.mentioned_user_ids = []
    message = await db.get_one(RoomMessage, UUID(wrapped["messageId"]))
    message.reply_to_message_id = None
    await db.flush()
    assert await project_message(db, actor, scope, reply_event) is None


async def test_current_company_rules_apply_to_retained_posts_and_credential_fields(
    db: AsyncSession,
    writer: RoomWriter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = "timeline-fixture@example.invalid"
    dummy = "not-a-real-token"
    # Simulate a retained post written before the company opted into masking.
    actor, _ = await _viewer(db, writer)
    tenant = await db.get_one(Tenant, actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        SETTINGS_KEY: ConversationGateConfig(web_mode="off").model_dump(mode="json"),
        WEB_PUBLISHED_KEY: False,
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    post = await writer.accept("room_post", text=f"Contact {email}. api_key={dummy}")
    actor, initial = await _viewer(db, writer)
    event = await _event(db, post["messageId"])
    original = await project_message(db, actor, initial, event)
    assert original is not None and original.body is not None
    assert email in original.body and dummy not in original.body

    company = ConversationGateConfig(web_mode="enforce", prohibit_original=True)
    tenant.settings = {
        **tenant.settings,
        SETTINGS_KEY: company.model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    _, stronger = await _viewer(db, writer)
    masked = await project_message(db, actor, stronger, event)
    assert masked is not None and masked.body is not None
    assert email not in masked.body and dummy not in masked.body
    assert not masked.can_edit and masked.can_delete

    tenant.settings = {
        **tenant.settings,
        SETTINGS_KEY: company.model_copy(update={"on_detection": "block"}).model_dump(mode="json"),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    _, restrictive = await _viewer(db, writer)
    assert await project_message(db, actor, restrictive, event) is None


async def test_group_loads_public_posts_once_and_checks_output_in_each_receivers_context(
    db: AsyncSession,
    writer: RoomWriter,
    member: AuthSession,
) -> None:
    first = await writer.accept("room_post", text="Compare opal orchard with summer rain.")
    second = await writer.accept("room_post", text="Keep the plain message.")
    mentioned = await writer.accept(
        "room_post", text="Hello", recipientIds=[{"kind": "user", "id": member.body["user"]["id"]}]
    )
    reply = await writer.accept("room_post", text="Follow-up", replyToMessageId=first["messageId"])
    target = await writer.accept("room_post", text="A post with a material output.")
    actor, scope = await _viewer(db, writer)
    db.add(
        RoomMessageFileOutput(
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=scope.room_id,
            message_id=UUID(target["messageId"]),
            message_version=1,
            result_file_format="text",
        )
    )
    await db.commit()
    candidates = [
        await _event(db, ref["messageId"]) for ref in (first, second, mentioned, reply, target)
    ]
    keys = [row.id for row in candidates]
    counted = Mock(return_value=None)
    engine = db.get_bind()
    sql_event.listen(engine, "before_cursor_execute", counted)
    try:
        posts = await prepare_group_public_posts(db, actor, scope, [*keys, keys[0], uuid4()])
    finally:
        sql_event.remove(engine, "before_cursor_execute", counted)
    assert counted.call_count == 1
    assert set(posts) == set(keys[:2])
    post = posts[keys[0]]
    assert post.receipt_id == candidates[0].origin_id
    assert post.sequence == candidates[0].seq
    assert post.body not in repr(post)
    normal = await project_message(db, actor, scope, candidates[0])
    assert normal is not None and normal.body is not None
    assert await render_group_public_post(actor, scope, post) == normal

    previous = set_run_secrets(["opal orchard"])
    try:
        masked = await render_group_public_post(actor, scope, post)
        assert masked is not None and masked.body is not None
        assert "opal orchard" not in masked.body and "summer rain" in masked.body
        assert masked == await project_message(db, actor, scope, candidates[0])
    finally:
        reset_run_secrets(previous)
    assert await render_group_public_post(actor, scope, post) == normal
    assert await render_group_public_post(actor, replace(scope, room_id=uuid4()), post) is None
    assert (
        await render_group_public_post(actor, replace(scope, assignment_id=uuid4()), post) is None
    )

    await writer.accept(
        "room_edit", messageId=first["messageId"], expectedVersion=1, text="Replacement."
    )
    _, changed = await _viewer(db, writer)
    assert changed.visibility_version != scope.visibility_version
    assert await render_group_public_post(actor, changed, post) is None
    assert not await prepare_group_public_posts(db, actor, scope, keys)
    assert set(await prepare_group_public_posts(db, actor, changed, keys)) == {keys[1]}

    remaining = (
        await db.scalars(
            select(RoomMessageVersion).where(
                RoomMessageVersion.message_id == UUID(second["messageId"]),
                RoomMessageVersion.version == 1,
            )
        )
    ).one()
    remaining.body = "Substituted after the receipt was issued."
    await db.flush()
    assert not await prepare_group_public_posts(db, actor, changed, [keys[1]])
