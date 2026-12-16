"""A public reply may reference only a target its author can still receive."""

from collections.abc import AsyncGenerator
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import get_authz
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.room_text import AdmittedRoomText, RoomTextScope
from app.dependencies import get_db
from app.migrations.org_authz_v1.contracts import TENANT
from app.models.organization import Tenant
from app.models.room_journal import RoomCommandReceipt, RoomMessageVersion
from app.models.room_work import RoomMessage
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import room_message_commands, room_reply_anchors
from app.services.room_result_recovery import recover_room_result
from app.services.tenants.versioning import bump_timestamp
from tests.authz.h01_support import acting_as
from tests.conftest import AuthSession, override_get_db
from tests.legacy_chat_fixture import legacy_chat_settings
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.management_api_fixture import member
from tests.rooms.test_room_message_commands import RoomWriter, enable_room_text, new_room
from tests.rooms.test_room_result_publication import _finish

__all__ = ["enable_room_text", "member"]


@pytest.fixture
async def writer(raw_client: AsyncClient, member: AuthSession) -> RoomWriter:
    return RoomWriter(raw_client, await new_room(raw_client, member), member)


async def _receipt_count(db: AsyncSession, room: str) -> int:
    value = await db.scalar(
        select(func.count())
        .select_from(RoomCommandReceipt)
        .where(RoomCommandReceipt.room_id == UUID(room))
    )
    assert value is not None
    return value


async def test_new_reply_and_successful_replay_require_current_parent_egress(
    db: AsyncSession, writer: RoomWriter
) -> None:
    tenant = await db.get_one(Tenant, TENANT)
    tenant.settings = {**tenant.settings, **legacy_chat_settings()}
    await db.commit()
    parent = await writer.accept(
        "room_post", text="Contact the fixture at room.reply@example.invalid"
    )
    key = str(uuid4())
    arguments = {"replyToMessageId": parent["messageId"], "text": "Thanks for the earlier post."}
    existing = await writer.accept("room_post", key=key, **arguments)
    nested_key = str(uuid4())
    nested_arguments = {"replyToMessageId": existing["messageId"], "text": "One more question"}
    nested = await writer.accept("room_post", key=nested_key, **nested_arguments)

    await db.refresh(tenant)
    tenant.settings = {
        **tenant.settings,
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", prohibit_original=True, entity_actions={"EMAIL": "block"}
        ).model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()

    for original_key, saved, target in (
        (key, existing, arguments),
        (nested_key, nested, nested_arguments),
    ):
        for client_key in (original_key, str(uuid4())):
            blocked = await writer.send("room_post", key=client_key, **target)
            assert blocked.status_code == 404, blocked.text
            assert saved["receiptId"] not in blocked.text
            assert parent["messageId"] not in blocked.text
    assert await _receipt_count(db, writer.room) == 3


async def test_withdrawn_parent_cannot_be_reused_even_by_previously_authorized_author(
    db: AsyncSession, writer: RoomWriter
) -> None:
    parent = await writer.accept("room_post", text="Public during the original reply")
    key = str(uuid4())
    arguments = {"replyToMessageId": parent["messageId"], "text": "Follow-up"}
    first = await writer.accept("room_post", key=key, **arguments)
    await writer.accept("room_delete", messageId=parent["messageId"], expectedVersion=1)

    for client_key in (key, str(uuid4())):
        withdrawn = await writer.send("room_post", key=client_key, **arguments)
        assert withdrawn.status_code == 404
        assert (
            first["receiptId"] not in withdrawn.text and parent["messageId"] not in withdrawn.text
        )
    assert await _receipt_count(db, writer.room) == 3


async def test_parent_inspection_releases_database_connection_on_both_submission_and_replay(
    writer: RoomWriter, raw_test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = "Public source inspected outside the writer transaction"
    parent = await writer.accept("room_post", text=original)
    sessions: list[AsyncSession] = []
    inspected = 0

    async def expose_request_session() -> AsyncGenerator[AsyncSession, None]:
        async for session in override_get_db():
            sessions.append(session)
            yield session

    check = room_reply_anchors.checked_message_text

    async def check_while_detached(policy: GatePolicy, body: str, *, direction: Direction) -> str:
        nonlocal inspected
        if body == original:
            assert direction == "egress" and not sessions[-1].in_transaction()
            inspected += 1
        return await check(policy, body, direction=direction)

    monkeypatch.setitem(raw_test_app.dependency_overrides, get_db, expose_request_session)
    monkeypatch.setattr(room_reply_anchors, "checked_message_text", check_while_detached)
    key = str(uuid4())
    arguments = {"replyToMessageId": parent["messageId"], "text": "A standalone reply"}
    accepted = await writer.accept("room_post", key=key, **arguments)
    assert accepted == await writer.accept("room_post", key=key, **arguments)
    assert inspected == 2


async def test_reply_requires_the_checked_revision_of_its_public_target(
    db: AsyncSession, writer: RoomWriter
) -> None:
    parent = await writer.accept("room_post", text="Authenticated source")
    revision = (
        await db.scalars(
            select(RoomMessageVersion).where(
                RoomMessageVersion.message_id == UUID(parent["messageId"]),
                RoomMessageVersion.version == 1,
            )
        )
    ).one()
    revision.body = "Unsigned replacement"
    await db.commit()
    response = await writer.send(
        "room_post", replyToMessageId=parent["messageId"], text="Reply to the original"
    )
    assert response.status_code == 404 and "Unsigned replacement" not in response.text
    assert await _receipt_count(db, writer.room) == 1


async def test_edit_committed_while_reply_is_examined_requires_a_fresh_anchor(
    db: AsyncSession, writer: RoomWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = await writer.accept("room_post", text="First version of the target")
    key = str(uuid4())
    arguments = {"replyToMessageId": parent["messageId"], "text": "I reviewed the target"}
    inspect = room_message_commands.inspect_room_text
    edits = []

    async def inspect_during_edit(
        scope: RoomTextScope, policy: GatePolicy, text: str
    ) -> AdmittedRoomText:
        admitted = await inspect(scope, policy, text)
        if scope.command_id == UUID(key) and not edits:
            edits.append(
                await writer.accept(
                    "room_edit",
                    messageId=parent["messageId"],
                    expectedVersion=1,
                    text="Changed target",
                )
            )
        return admitted

    monkeypatch.setattr(room_message_commands, "inspect_room_text", inspect_during_edit)
    blocked = await writer.send("room_post", key=key, **arguments)
    assert [edit["messageVersion"] for edit in edits] == [2]
    assert blocked.status_code in (409, 503), blocked.text
    assert await _receipt_count(db, writer.room) == 2
    await db.commit()
    accepted = await writer.accept("room_post", key=key, **arguments)
    assert accepted["threadId"] == parent["threadId"]


async def test_requester_preview_is_never_a_public_reply_target_until_release(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = await _finish(db, monkeypatch, mode="per_user")
    rows = case.rows
    room_id = str(rows.room.id)
    result_id = await recover_room_result(rows.actor, rows.run.id)
    assert result_id is not None
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: case.authz)
    writer = RoomWriter(client, room_id)
    key = str(uuid4())
    arguments = {"replyToMessageId": str(result_id), "text": "A public response to the answer"}
    for actor in (rows.actor, case.reader):
        with acting_as(test_app, actor.user_id):
            unseen = await writer.send("room_post", key=key, **arguments)
        assert unseen.status_code == 404 and str(result_id) not in unseen.text
    with acting_as(test_app, rows.actor.user_id):
        published = await writer.send(
            "room_publish",
            assignmentId=str(rows.assignment.id),
            resultId=str(result_id),
            expectedVersion=1,
        )
    assert published.status_code == 200, published.text
    with acting_as(test_app, case.reader.user_id):
        reply = await writer.accept("room_post", key=key, **arguments)
    row = await db.get_one(RoomMessage, UUID(reply["messageId"]))
    assert row.reply_to_result_id == result_id and row.reply_to_message_id is None
    assert str(row.thread_id) == reply["threadId"]
    await db.commit()

    room_ref = f"room:{room_id}"
    moderation = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{rows.actor.user_id}", "can_moderate", room_ref),
            (f"user:{case.reader.user_id}", "can_view", room_ref),
            (f"user:{case.reader.user_id}", "can_post", room_ref),
        ],
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: moderation)
    with acting_as(test_app, rows.actor.user_id):
        await writer.accept(
            "room_hide", messageId=reply["messageId"], expectedVersion=1, reason="inappropriate"
        )
    with acting_as(test_app, case.reader.user_id):
        hidden = await writer.send(
            "room_post", text="A new response", replyToMessageId=reply["messageId"]
        )
        visible = await writer.accept(
            "room_post", text="The result remains public", replyToMessageId=str(result_id)
        )
    assert hidden.status_code == 404 and reply["messageId"] not in hidden.text
    assert visible["threadId"] == reply["threadId"]
