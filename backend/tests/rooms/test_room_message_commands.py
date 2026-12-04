"""Cookie-authenticated Room commands, durable receipts and immutable assignment inputs."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import ExecutionContext
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.runtime import get_authz
from app.config import settings
from app.exceptions import NotFoundError
from app.migrations.org_authz_v1.contracts import ORG, TENANT
from app.models.authz import ResourceGrant
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.room import RoomMemberPeriod
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.room_journal import claim_command
from app.services.room_message_versions import append_message_version
from app.services.tenants.versioning import bump_timestamp
from app.services.user_service import delete_user
from tests.authz.d04_support import OTHER_USER_ID, AuthzSwitch, authz
from tests.authz.h01_support import acting_as
from tests.conftest import AuthSession, engine, make_agent, make_model, register_session
from tests.rooms.direct_work_fixture import make_direct_work
from tests.rooms.management_api_fixture import ROOMS, member
from tests.rooms.member_period_fixture import seed_confirmed_membership

__all__ = ["authz", "member"]


@pytest.fixture(autouse=True)
def enable_room_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)


async def new_room(client: AsyncClient, actor: AuthSession) -> str:
    response = await client.post(ROOMS, json={}, headers=actor.headers())
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def send(
    client: AsyncClient,
    room: str,
    operation: str,
    *,
    actor: AuthSession | None = None,
    key: str | None = None,
    **arguments: object,
) -> Response:
    key = key or str(uuid4())
    return await client.post(
        f"{ROOMS}/{room}/commands",
        headers=actor.headers() if actor else {},
        json={
            "threadId": room,
            "runId": f"mctl1:{operation}:{key}",
            "protocolVersion": "1.0",
            "messages": [],
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": {
                "moldy": {"operation": operation, "clientRequestId": key, **arguments}
            },
        },
    )


def receipt(response: Response, room: str, operation: str) -> dict:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    assert [frame["type"] for frame in frames] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert frames[1]["name"] == "moldy.command_receipt"
    value = frames[1]["value"]
    assert value["operation"] == operation and value["status"] == "accepted"
    assert UUID(value["receiptId"])
    for frame in (frames[0], frames[2]):
        assert (frame["threadId"], frame["runId"]) == (
            room,
            f"mctl1:{operation}:{value['clientRequestId']}",
        )
    assert set(value) <= {
        "operation",
        "clientRequestId",
        "receiptId",
        "status",
        "messageId",
        "messageVersion",
        "threadId",
        "requestId",
        "assignmentIds",
        "taskId",
    }
    return value


@dataclass(frozen=True)
class RoomWriter:
    client: AsyncClient
    room: str
    actor: AuthSession | None = None

    async def send(
        self, operation: str, *, key: str | None = None, **arguments: object
    ) -> Response:
        return await send(self.client, self.room, operation, actor=self.actor, key=key, **arguments)

    async def accept(self, operation: str, *, key: str | None = None, **arguments: object) -> dict:
        response = await self.send(operation, key=key, **arguments)
        return receipt(response, self.room, operation)


async def test_human_posts_and_replies_have_one_receipt_and_no_work(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    key = str(uuid4())
    member_id = member.body["user"]["id"]
    args = {
        "text": "Please quote @Review without selecting an agent",
        "audience": "humans",
        "recipientIds": [{"kind": "user", "id": member_id}],
    }
    first = await writer.send("room_post", key=key, **args)
    root = receipt(first, room, "room_post")
    assert args["text"] not in first.text
    assert not root.get("requestId") and not root.get("assignmentIds")
    post = await db.get_one(RoomMessage, UUID(root["messageId"]))
    assert post.author_user_id == UUID(member_id) and post.author_name_snapshot == "Room member"
    first_version = (
        await db.scalars(
            select(RoomMessageVersion).where(
                RoomMessageVersion.message_id == post.id, RoomMessageVersion.version == 1
            )
        )
    ).one()
    assert first_version.mentioned_user_ids == [member_id]
    persisted_receipt = await db.get_one(RoomCommandReceipt, UUID(root["receiptId"]))
    assert persisted_receipt.digest_version.startswith("tenant-hmac-v1:")
    await db.commit()
    assert root == await writer.accept("room_post", key=key, **args)
    assert (await writer.send("room_post", key=key, text="Changed intent")).status_code == 409
    answer = await writer.accept(
        "room_post", text="Reply to the quoted text", replyToMessageId=root["messageId"]
    )
    assert answer["threadId"] == root["threadId"] and answer["messageId"] != root["messageId"]
    reply = await db.get_one(RoomMessage, UUID(answer["messageId"]))
    assert reply.reply_to_message_id == UUID(root["messageId"])
    assert list(await db.scalars(select(RoomEvent.message_id).order_by(RoomEvent.seq))) == [
        UUID(root["messageId"]),
        reply.id,
    ]
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 2
    assert await db.scalar(select(func.count()).select_from(RoomMessageVersion)) == 2
    for model in (RoomRequest, RoomTask, RoomAssignment, Conversation, ConversationRun):
        assert await db.scalar(select(func.count()).select_from(model)) == 0


async def test_untargeted_request_reserves_one_task_without_starting_work(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    key = str(uuid4())
    args = {"text": "지난달 환불 사유를 정리해 주세요", "requestAgent": True}
    saved = await writer.accept("room_post", key=key, **args)
    assert saved == await writer.accept("room_post", key=key, **args)
    assert "assignmentIds" not in saved
    task = await db.get(RoomTask, UUID(saved["taskId"]))
    assert (
        task and task.initial_room_agent_id is None and str(task.request_id) == saved["requestId"]
    )
    assert (await writer.send("room_post", key=key, text=args["text"])).status_code == 409
    for extra in ({"audience": "humans"}, {"replyToMessageId": saved["messageId"]}):
        assert (await writer.send("room_post", **args, **extra)).status_code == 422
    for model in (RoomRequest, RoomTask):
        assert await db.scalar(select(func.count()).select_from(model)) == 1
    for model in (RoomAssignment, Conversation, ConversationRun):
        assert await db.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize(("decision", "stored"), [("cancel", "canceled"), ("dismiss", "dismissed")])
async def test_close_untargeted_request_is_private_and_idempotent(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, decision: str, stored: str
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    pending = await writer.accept("room_post", text="환불 사유 분석", requestAgent=True)
    args = {"taskId": pending["taskId"], "decision": decision}
    key = str(uuid4())
    result = await writer.accept("room_close_request", key=key, **args)
    assert result == await writer.accept("room_close_request", key=key, **args)
    assert result["requestId"] == pending["requestId"]
    assert (await writer.send("room_close_request", **args)).status_code == 409
    request = await db.get(RoomRequest, UUID(pending["requestId"]), populate_existing=True)
    assert request and request.routing_disposition == stored
    assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 0


async def test_edit_delete_preserve_accepted_version_and_stale_edits_never_commit(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    first = await writer.accept("room_post", text="First revision")
    source = {"messageId": first["messageId"], "expectedVersion": 1}
    edit_key = str(uuid4())
    changed = await writer.accept("room_edit", key=edit_key, text="Edited revision", **source)
    assert changed["messageVersion"] == 2
    assert (await writer.send("room_edit", text="Stale revision", **source)).status_code == 409
    assert (await writer.send("room_delete", **source)).status_code == 409
    deleted = await writer.accept("room_delete", messageId=first["messageId"], expectedVersion=2)
    assert deleted["messageVersion"] == 3
    retried = await writer.accept("room_edit", key=edit_key, text="Edited revision", **source)
    assert retried == changed
    assert (
        await writer.send(
            "room_edit", text="Undo tombstone", messageId=first["messageId"], expectedVersion=3
        )
    ).status_code == 409
    versions = (
        (
            await db.execute(
                select(
                    RoomMessageVersion.version, RoomMessageVersion.state, RoomMessageVersion.body
                ).order_by(RoomMessageVersion.version)
            )
        )
        .tuples()
        .all()
    )
    assert versions == [
        (1, "posted", "First revision"),
        (2, "edited", "Edited revision"),
        (3, "deleted", None),
    ]
    assert list(await db.scalars(select(RoomEvent.kind).order_by(RoomEvent.seq))) == [
        "message.posted",
        "message.edited",
        "message.deleted",
    ]
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 3


async def test_admission_failure_is_retryable_with_same_key_and_receipt_is_private(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    other_room = await new_room(raw_client, member)
    foreign = receipt(
        await send(raw_client, other_room, "room_post", actor=member, text="Private to other room"),
        other_room,
        "room_post",
    )
    key = str(uuid4())
    assert (
        await send(raw_client, room, "room_post", text="Missing CSRF", key=key)
    ).status_code == 403
    assert (
        await writer.send(
            "room_post", text="Cross-room reply", key=key, replyToMessageId=foreign["messageId"]
        )
    ).status_code == 404
    assert (
        await writer.send(
            "room_post",
            text="Unknown user",
            key=key,
            recipientIds=[{"id": str(uuid4()), "kind": "user"}],
        )
    ).status_code == 404
    assert (
        await writer.send(
            "room_post",
            text="Unknown agent",
            key=key,
            recipientIds=[{"id": str(uuid4()), "kind": "agent"}],
        )
    ).status_code == 404
    assert (
        await writer.send(
            "room_post",
            text="Disallowed agent",
            key=key,
            audience="humans",
            recipientIds=[{"id": str(uuid4()), "kind": "agent"}],
        )
    ).status_code == 422
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    command = {"key": key, "text": "A later, authorized first acceptance"}
    assert (await writer.send("room_post", **command)).status_code == 503
    assert (
        await db.scalar(
            select(func.count())
            .select_from(RoomCommandReceipt)
            .where(RoomCommandReceipt.room_id == UUID(room))
        )
        == 0
    )
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    accepted = await writer.accept("room_post", **command)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    assert await writer.accept("room_post", **command) == accepted
    outsider = await register_session(
        raw_client, email="room-command-outsider@example.com", name="Outsider"
    )
    denied = await send(raw_client, room, "room_post", actor=outsider, **command)
    assert denied.status_code == 404 and accepted["receiptId"] not in denied.text


async def test_only_selected_same_name_agent_runs_and_edits_keep_its_pinned_input(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    model = await make_model(db)
    agent_ids = []
    for _ in range(2):
        agent = await make_agent(
            db,
            model_id=model.id,
            user_id=UUID(member.body["user"]["id"]),
            tenant_id=TENANT,
            org_id=ORG,
            name="Same display name",
        )
        agent_ids.append(agent.id)
    await db.commit()
    for agent_id in agent_ids:
        added = await raw_client.post(
            f"{ROOMS}/{room}/agents",
            headers=member.headers(),
            json={"agent_id": str(agent_id), "role": "writer"},
        )
        assert added.status_code == 201, added.text
    command = {
        "text": "@Same display name review this",
        "recipientIds": [{"kind": "agent", "id": str(agent_ids[1])}],
    }
    key = str(uuid4())
    accepted = await writer.accept("room_post", key=key, **command)
    assert await writer.accept("room_post", key=key, **command) == accepted
    assert len(accepted["assignmentIds"]) == 1
    assignment = await db.get_one(RoomAssignment, UUID(accepted["assignmentIds"][0]))
    message_id = UUID(accepted["messageId"])
    assert assignment.agent_id == agent_ids[1]
    assert (assignment.request_id, assignment.input_message_id, assignment.input_version) == (
        UUID(accepted["requestId"]),
        message_id,
        1,
    )
    await db.commit()
    await writer.accept(
        "room_edit", messageId=str(message_id), expectedVersion=1, text="Edited @Same display name"
    )
    await db.refresh(assignment)
    assert assignment.input_version == 1
    assert (await db.get_one(RoomMessage, message_id)).body == command["text"]
    assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 1


async def _manager_room(client: AsyncClient, db: AsyncSession, authz: AuthzSwitch) -> RoomWriter:
    work = await make_direct_work(db, agent_count=0)
    room = str(work.room.id)
    db.add(
        ResourceGrant(
            tenant_id=work.actor.tenant_id,
            org_id=work.actor.org_id,
            resource_type="room",
            resource_id=work.room.id,
            relation="manager",
            principal_type="user",
            principal_id=OTHER_USER_ID,
        )
    )
    await seed_confirmed_membership(db, OTHER_USER_ID, work.room)
    await db.commit()
    authz.use(
        frozenset(
            (f"user:{actor_id}", verb, f"room:{room}")
            for actor_id in (OTHER_USER_ID, work.actor.user_id)
            for verb in ("can_view", "can_post", "can_moderate")
        )
    )
    return RoomWriter(client, room)


async def test_manager_can_hide_another_members_post_but_cannot_edit_their_words(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, authz: AuthzSwitch
) -> None:
    writer = await _manager_room(client, db, authz)
    owner_post = await writer.accept("room_post", text="An original member's post")
    refs = {"messageId": owner_post["messageId"], "expectedVersion": 1}
    with acting_as(test_app, OTHER_USER_ID):
        for op, extra in (("room_edit", {"text": "Change the other author"}), ("room_delete", {})):
            denied = await writer.send(op, **refs, **extra)
            assert denied.status_code in (403, 404), denied.text
        hidden = await writer.accept("room_hide", **refs, reason="personal_data")
    assert hidden["messageVersion"] == 2
    row = (
        await db.scalars(
            select(RoomMessageVersion).where(
                RoomMessageVersion.message_id == UUID(owner_post["messageId"]),
                RoomMessageVersion.version == 2,
            )
        )
    ).one()
    assert row.body is None and row.state == "hidden" and (row.moderation_reason == "personal_data")
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 2


async def test_moderator_can_hide_and_replay_after_the_authors_account_is_erased(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    authz: AuthzSwitch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = await _manager_room(client, db, authz)
    # Account erasure runs outside HTTP and uses the process authority.
    service = await test_app.dependency_overrides[get_authz]()
    monkeypatch.setattr("app.authz.conversation_agent_checks.runtime_authz", lambda: service)
    with acting_as(test_app, OTHER_USER_ID):
        post = await writer.accept("room_post", text="Published before account erasure")
    await db.execute(text("PRAGMA foreign_keys = ON"))
    try:
        assert await db.scalar(text("PRAGMA foreign_keys")) == 1
        await delete_user(db, OTHER_USER_ID)
        await db.commit()
        assert (
            await db.scalar(
                select(RoomMemberPeriod.id).where(RoomMemberPeriod.user_id == OTHER_USER_ID)
            )
            is None
        )
        await db.commit()
        key = str(uuid4())
        args = {"messageId": post["messageId"], "expectedVersion": 1, "reason": "other"}
        hidden = await writer.accept("room_hide", key=key, **args)
        assert hidden["messageVersion"] == 2
        assert await writer.accept("room_hide", key=key, **args) == hidden
    finally:
        await db.rollback()
        await db.execute(text("PRAGMA foreign_keys = OFF"))
        await db.commit()


async def test_target_run_permission_is_required_again_to_replay_assignment_receipt(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch
) -> None:
    work = await make_direct_work(db, agent_count=1)
    writer = RoomWriter(client, str(work.room.id))
    agent = work.agents[0]
    grants = frozenset(
        (f"user:{work.actor.user_id}", permission, f"room:{work.room.id}")
        for permission in ("can_view", "can_post", "can_request")
    )
    key = str(uuid4())
    args = {"text": "Request a review", "recipientIds": [{"kind": "agent", "id": str(agent.id)}]}

    authz.use(grants)
    denied = await writer.send("room_post", key=key, **args)
    assert denied.status_code in (403, 404), denied.text
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 0
    assert await db.scalar(select(func.count()).select_from(RoomTask)) == 0
    await db.commit()

    authz.use(grants | {(f"user:{work.actor.user_id}", "can_run", f"agent:{agent.id}")})
    accepted = await writer.accept("room_post", key=key, **args)
    assert len(accepted["assignmentIds"]) == 1
    authz.use(grants)
    replay = await writer.send("room_post", key=key, **args)
    assert replay.status_code in (403, 404), replay.text
    assert accepted["receiptId"] not in replay.text
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 1
    assert await db.scalar(select(func.count()).select_from(RoomTask)) == 1


async def test_protected_post_and_edit_never_bind_original_to_a_storage_write(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    tenant = await db.get_one(Tenant, TENANT)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    forbidden = ("original-room-user@example.invalid", "edited-room-user@example.invalid")
    writes = 0

    def before_write(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        nonlocal writes
        if statement.lstrip().split(None, 1)[0].upper() in ("INSERT", "UPDATE", "DELETE"):
            writes += 1
            assert all(value not in repr(parameters) for value in forbidden)

    event.listen(engine.sync_engine, "before_cursor_execute", before_write)
    try:
        key = str(uuid4())
        first = await writer.accept("room_post", key=key, text=f"Inspect {forbidden[0]}")
        edit = await writer.accept(
            "room_edit",
            messageId=first["messageId"],
            expectedVersion=1,
            text=f"Inspect {forbidden[1]}",
        )
        assert edit["messageVersion"] == 2
        assert await writer.accept("room_post", key=key, text=f"Inspect {forbidden[0]}") == first
        # The two submitted values produce identical redacted text but distinct user intents.
        conflict = await writer.send("room_post", key=key, text=f"Inspect {forbidden[1]}")
        assert conflict.status_code == 409 and all(
            value not in conflict.text for value in forbidden
        )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before_write)
    assert writes > 0
    bodies = list(
        await db.scalars(select(RoomMessageVersion.body).order_by(RoomMessageVersion.version))
    )
    assert len(bodies) == 2 and bodies[0] == bodies[1] and bodies[0]
    assert all(value not in bodies[0] for value in forbidden)


async def test_rejoining_can_reply_to_public_history_without_reusing_an_old_private_receipt(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession
) -> None:
    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    key = str(uuid4())
    post = {"text": "Shared thread before leaving"}
    first = await writer.accept("room_post", key=key, **post)
    edit_key = str(uuid4())
    edit = {"messageId": first["messageId"], "expectedVersion": 1, "text": "Shared revision"}
    changed = await writer.accept("room_edit", key=edit_key, **edit)
    revision = {"messageId": first["messageId"], "expectedVersion": 2}
    assert (await writer.send("room_hide", reason="other", **revision)).status_code == 404
    period = (
        await db.scalars(
            select(RoomMemberPeriod).where(
                RoomMemberPeriod.room_id == UUID(room), RoomMemberPeriod.ended_at.is_(None)
            )
        )
    ).one()
    period.ended_at = datetime.now(UTC)
    await db.flush()
    db.add(
        RoomMemberPeriod(
            tenant_id=period.tenant_id,
            org_id=period.org_id,
            room_id=period.room_id,
            user_id=period.user_id,
            joined_at=datetime.now(UTC),
        )
    )
    await db.commit()
    replay = await writer.send("room_post", key=key, **post)
    assert replay.status_code == 409 and first["receiptId"] not in replay.text
    edit_replay = await writer.send("room_edit", key=edit_key, **edit)
    assert edit_replay.status_code == 404 and changed["receiptId"] not in edit_replay.text
    for operation, fields in (("room_edit", {"text": "Old author"}), ("room_delete", {})):
        denied = await writer.send(operation, **revision, **fields)
        assert denied.status_code == 404 and denied.json()["error"]["code"] == "ROOM_NOT_FOUND"
    reply = await writer.accept(
        "room_post", text="After rejoining", replyToMessageId=first["messageId"]
    )
    assert reply["threadId"] == first["threadId"]
    original = await db.get_one(RoomMessage, UUID(first["messageId"]))
    current = await db.get_one(RoomMessage, UUID(reply["messageId"]))
    actor = OrgContext(
        tenant_id=current.tenant_id, org_id=current.org_id, user_id=current.author_user_id
    )
    delete, _ = await claim_command(
        db,
        actor,
        room_id=current.room_id,
        command_id=uuid4(),
        operation="room_delete",
        payload=revision,
        member_period_id=current.member_period_id,
    )
    # The persistence layer also rejects a new-period receipt presented directly.
    with pytest.raises(NotFoundError):
        await append_message_version(
            db,
            actor,
            message=original,
            expected_version=2,
            state="deleted",
            body=None,
            receipt=delete,
            policy_version=None,
            detector_version=None,
        )
    await db.rollback()
    hidden = await writer.accept("room_hide", reason="other", **revision)
    assert hidden["messageVersion"] == 3
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 4


async def test_author_rename_during_detached_inspection_does_not_store_a_stale_snapshot(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import Iterable

    from sqlalchemy import update

    from app.conversation_gate.policy import GatePolicy
    from app.models.user import User
    from app.services import room_message_commands

    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    original = room_message_commands.inspect_display_names
    checks: list[list[str]] = []

    async def rename(policy: GatePolicy, values: Iterable[str]) -> dict[str, str | None]:
        names = list(values)
        checks.append(names)
        # The independent write lands while the command is waiting for its detector.
        await db.execute(
            update(User)
            .where(User.id == UUID(member.body["user"]["id"]))
            .values(display_name="새 이름")
        )
        await db.commit()
        return await original(policy, names)

    monkeypatch.setattr(room_message_commands, "inspect_display_names", rename)
    attempted = await writer.send("room_post", text="이름 변경 중 게시")
    assert attempted.status_code == 503 and attempted.json()["error"]["code"].endswith(
        "STALE_POLICY"
    )
    assert len(checks) == 1 and len(checks[0]) == 1
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 0
    assert await db.scalar(select(func.count()).select_from(RoomMessage)) == 0
    await db.commit()
    monkeypatch.setattr(room_message_commands, "inspect_display_names", original)
    accepted = await writer.accept("room_post", text="변경된 이름으로 게시")
    stored = await db.get_one(RoomMessage, UUID(accepted["messageId"]))
    assert stored.author_name_snapshot == "새 이름"


async def test_exact_retry_committed_after_lookup_while_preparing_a_versioned_edit(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.authz.service import AuthzService
    from app.services import room_commands

    room = await new_room(raw_client, member)
    writer = RoomWriter(raw_client, room, member)
    post = await writer.accept("room_post", text="원본")
    paused, resume = asyncio.Event(), asyncio.Event()
    original = room_commands._prepare

    async def pause_first(
        session: AsyncSession,
        actor: OrgContext,
        authz: AuthzService,
        room_id: UUID,
        command: room_commands.Command,
        digest: str,
        refs: room_commands._CommandReferences,
    ) -> room_commands.Apply:
        if not paused.is_set():
            # Release the first HTTP reader exactly as during an external policy check.
            await session.rollback()
            paused.set()
            await resume.wait()
        return await original(session, actor, authz, room_id, command, digest, refs)

    monkeypatch.setattr(room_commands, "_prepare", pause_first)
    key = str(uuid4())
    edit = {"messageId": post["messageId"], "expectedVersion": 1, "text": "바뀐 글"}
    first = asyncio.create_task(writer.accept("room_edit", key=key, **edit))
    try:
        await asyncio.wait_for(paused.wait(), timeout=10)
        completed = await writer.accept("room_edit", key=key, **edit)
    finally:
        resume.set()
    assert await asyncio.wait_for(first, timeout=10) == completed
    assert completed["messageVersion"] == 2
    assert await db.scalar(select(func.count()).select_from(RoomMessageVersion)) == 2
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 2
