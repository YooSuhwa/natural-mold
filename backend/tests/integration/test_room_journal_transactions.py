"""Rooms journal ordering and command idempotency on real PostgreSQL application sessions."""

import asyncio
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import database
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    AdmittedRoomText,
    RoomTextScope,
    admitted_room_text,
    admitted_room_text_digest,
    bind_room_message,
    inspect_room_text,
    read_room_text_policy,
)
from app.database import tenant_session
from app.exceptions import AppError
from app.jobs import wake
from app.models.room import Room, RoomMemberPeriod
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomMessage
from app.security import key_provider
from app.services.room_journal import (
    append_event,
    claim_command,
    finish_command,
    journal_page,
    journal_watermark,
    snapshot_journal,
)
from app.services.room_message_versions import append_message_version
from tests.authz.i06_rls_lab import RlsLab, async_url
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait

POLICY = "a" * 64


@dataclass(frozen=True)
class RoomOwner:
    context: OrgContext
    room_id: UUID
    period_id: UUID


def _room(lab: RlsLab, context: OrgContext) -> RoomOwner:
    room_id, period_id = uuid4(), uuid4()
    scope = {"tenant_id": context.tenant_id, "org_id": context.org_id, "user_id": context.user_id}
    with lab.admin.begin() as db:
        db.execute(insert(Room).values(id=room_id, **scope))
        db.execute(
            insert(RoomMemberPeriod).values(
                id=period_id, room_id=room_id, confirmed_sources={"owner": None}, **scope
            )
        )
    return RoomOwner(context, room_id, period_id)


@pytest.fixture
def owner(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> RoomOwner:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    return _room(lab, actor(lab, lab.tenant_a).context)


@dataclass(frozen=True)
class Posted:
    receipt_id: UUID
    event_id: UUID
    message_id: UUID
    seq: int
    replayed: bool


async def _inspect_revision(
    db: AsyncSession,
    owner: RoomOwner,
    receipt: RoomCommandReceipt,
    message_id: UUID,
    thread_id: UUID,
    body: str,
    operation: Literal["post", "edit"],
) -> AdmittedRoomText:
    scope = RoomTextScope(
        tenant_id=owner.context.tenant_id,
        org_id=owner.context.org_id,
        room_id=owner.room_id,
        actor_user_id=owner.context.user_id,
        member_period_id=owner.period_id,
        command_id=receipt.command_id,
        command_digest=receipt.request_digest,
        operation=operation,
        target_id=message_id,
        thread_id=thread_id,
        target_version=1 if operation == "post" else 2,
        audience="room",
    )
    policy = await read_room_text_policy(db, owner.context.tenant_id)
    proof = await inspect_room_text(scope, policy, body)
    assert await admitted_room_text(db, scope, proof) == proof.text
    return proof


async def _post(db: AsyncSession, owner: RoomOwner, command_id: UUID, body: str) -> Posted:
    """Use the transaction building blocks with an already admitted test message."""
    receipt, replayed = await claim_command(
        db,
        owner.context,
        room_id=owner.room_id,
        command_id=command_id,
        operation="room_post",
        payload={"body": body, "target_agent_ids": []},
        member_period_id=owner.period_id,
    )
    if replayed:
        event = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == owner.room_id,
                    RoomEvent.origin_kind == "command",
                    RoomEvent.origin_id == receipt.id,
                )
            )
        ).one()
        assert event.message_id is not None
        assert receipt.result is not None
        assert receipt.result["messageId"] == str(event.message_id)
        assert receipt.result["messageVersion"] == event.message_version
        return Posted(receipt.id, event.id, event.message_id, event.seq, True)
    message_id = uuid4()
    proof = await _inspect_revision(db, owner, receipt, message_id, message_id, body, "post")
    message = RoomMessage(
        id=message_id,
        room_id=owner.room_id,
        tenant_id=owner.context.tenant_id,
        org_id=owner.context.org_id,
        author_user_id=owner.context.user_id,
        member_period_id=owner.period_id,
        thread_id=message_id,
        client_request_id=str(command_id),
        body=proof.text,
        target_agent_ids=[],
    )
    bind_room_message(message, proof.scope, proof)
    db.add(message)
    await db.flush()
    version = await append_message_version(
        db,
        owner.context,
        message=message,
        expected_version=0,
        body=proof.text,
        admission=proof,
        receipt=receipt,
        policy_version=proof.policy.version,
        policy_semantic_digest=room_policy_semantic_digest(proof.policy),
        detector_version=proof.policy.detector_version,
        body_digest=admitted_room_text_digest(proof.scope, proof),
    )
    event = await append_event(
        db,
        owner.context,
        room_id=owner.room_id,
        origin_kind="command",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        kind="message.posted",
        policy_version=proof.policy.version,
        message_id=message.id,
        message_version=version.version,
    )
    await finish_command(
        db,
        receipt,
        {
            "messageId": str(message.id),
            "messageVersion": version.version,
            "threadId": str(message.thread_id),
        },
    )
    return Posted(receipt.id, event.id, message.id, event.seq, False)


@pytest.mark.parametrize("commit_first", [True, False], ids=["lost-response", "writer-rollback"])
async def test_retried_command_has_one_effect_and_no_counter_gap(
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
    commit_first: bool,
) -> None:
    command_id = uuid4()
    async with (
        tenant_session(owner.context, maker=sessions) as writer,
        tenant_session(owner.context, maker=sessions) as reader,
    ):
        assert await writer.scalar(
            text(
                "SELECT NOT rolsuper AND NOT rolbypassrls "
                "AND oid <> (SELECT relowner FROM pg_class WHERE oid='room_events'::regclass) "
                "FROM pg_roles WHERE rolname=current_user"
            )
        )
        first = await _post(writer, owner, command_id, "Opening note")
        assert first.seq == 1 and not first.replayed
        async with asyncio.timeout(5):
            assert await journal_watermark(reader, owner.context, room_id=owner.room_id) == 0
        if commit_first:
            await writer.commit()
        else:
            await writer.rollback()

    async with tenant_session(owner.context, maker=sessions) as retry:
        result = await _post(retry, owner, command_id, "Opening note")
        assert result.replayed is commit_first and result.seq == 1
        if commit_first:
            assert result.receipt_id == first.receipt_id and result.event_id == first.event_id
        await retry.commit()

    async with tenant_session(owner.context, maker=sessions) as checked:
        for model in (RoomCommandReceipt, RoomMessage, RoomMessageVersion, RoomEvent):
            assert (
                await checked.scalar(
                    select(func.count()).select_from(model).where(model.room_id == owner.room_id)
                )
                == 1
            )
        assert await journal_watermark(checked, owner.context, room_id=owner.room_id) == 1
        with pytest.raises(AppError) as conflict:
            await _post(checked, owner, command_id, "Different note")
        assert conflict.value.status == 409
        await checked.rollback()
        assert await journal_watermark(checked, owner.context, room_id=owner.room_id) == 1


async def test_receipt_replays_canonical_payload_across_key_rotation_and_scopes(
    lab: RlsLab,
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_key, new_key = secrets.token_bytes(32), secrets.token_bytes(32)
    command_id, body = uuid4(), "합성 문장"
    payload = {"target_agent_ids": [], "body": body}

    def expected_digest(scope: RoomOwner, key: bytes) -> str:
        tenant_key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"moldy-ag-ui-receipt-v1\x00" + scope.context.tenant_id.bytes,
        ).derive(key)
        fields = [
            "room-command-v1",
            str(scope.context.org_id),
            str(scope.room_id),
            str(scope.context.user_id),
            str(scope.period_id),
            str(command_id),
            "room_post",
            payload,
        ]
        encoded = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hmac.digest(tenant_key, hashlib.sha256(encoded.encode()).digest(), "sha256").hex()

    monkeypatch.setattr(settings, "encryption_keys", old_key.hex())
    key_provider.reset_cache()
    try:
        async with tenant_session(owner.context, maker=sessions) as db:
            first = await _post(db, owner, command_id, body)
            await db.commit()
            stored = await db.get_one(RoomCommandReceipt, first.receipt_id)
            assert stored.request_digest == expected_digest(owner, old_key)

        monkeypatch.setattr(settings, "encryption_keys", f"{new_key.hex()},{old_key.hex()}")
        key_provider.reset_cache()
        async with tenant_session(owner.context, maker=sessions) as db:
            replay, existing = await claim_command(
                db,
                owner.context,
                room_id=owner.room_id,
                command_id=command_id,
                operation="room_post",
                member_period_id=owner.period_id,
                payload=payload,
            )
            assert existing and replay.id == first.receipt_id
            assert replay.request_digest == expected_digest(owner, old_key)
            assert replay.result is not None
            same = await finish_command(db, replay, replay.result)
            assert same.id == first.receipt_id
            with pytest.raises(AppError) as conflict:
                await finish_command(db, replay, {**replay.result, "messageVersion": 2})
            assert conflict.value.status == 409
            await db.rollback()

        other = _room(lab, owner.context)
        async with tenant_session(other.context, maker=sessions) as db:
            second = await _post(db, other, command_id, body)
            assert not second.replayed and second.receipt_id != first.receipt_id
            await db.commit()
            stored = await db.get_one(RoomCommandReceipt, second.receipt_id)
            assert stored.request_digest == expected_digest(other, new_key)
    finally:
        key_provider.reset_cache()


async def test_writers_serialize_per_room_but_independent_room_commits(
    lab: RlsLab,
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    other = _room(lab, owner.context)
    async with (
        tenant_session(owner.context, maker=sessions) as first,
        tenant_session(owner.context, maker=sessions) as second,
        tenant_session(owner.context, maker=sessions) as independent,
    ):
        opening = await _post(first, owner, uuid4(), "First")
        async with asyncio.timeout(5):
            parallel = await _post(independent, other, uuid4(), "Separate room")
            await independent.commit()
        waiter = await second.scalar(text("SELECT pg_backend_pid()"))
        assert waiter is not None
        next_post = asyncio.create_task(_post(second, owner, uuid4(), "Second"))
        following = await commit_after_lock_wait(first, waiter, next_post)
        await second.commit()
        assert (opening.seq, following.seq, parallel.seq) == (1, 2, 1)

    async with tenant_session(owner.context, maker=sessions) as read:
        first_page = await journal_page(
            read, owner.context, room_id=owner.room_id, after=0, through=2, limit=1
        )
        second_page = await journal_page(
            read, owner.context, room_id=owner.room_id, after=1, through=2, limit=1
        )
        assert [e.id for e in (*first_page, *second_page)] == [opening.event_id, following.event_id]


async def test_concurrent_post_replay_uses_the_committed_receipt(
    owner: RoomOwner, sessions: async_sessionmaker[AsyncSession]
) -> None:
    key = uuid4()
    async with (
        tenant_session(owner.context, maker=sessions) as first,
        tenant_session(owner.context, maker=sessions) as retry,
    ):
        result = await _post(first, owner, key, "One post")
        waiter = await retry.scalar(text("SELECT pg_backend_pid()"))
        assert waiter is not None
        replay = asyncio.create_task(_post(retry, owner, key, "One post"))
        confirmed = await commit_after_lock_wait(first, waiter, replay)
        assert confirmed.replayed and (confirmed.receipt_id, confirmed.event_id) == (
            result.receipt_id,
            result.event_id,
        )
        await retry.commit()
    async with tenant_session(owner.context, maker=sessions) as read:
        assert await journal_watermark(read, owner.context, room_id=owner.room_id) == 1


async def _edit(
    db: AsyncSession, owner: RoomOwner, message_id: UUID, command_id: UUID, body: str
) -> int:
    receipt, replayed = await claim_command(
        db,
        owner.context,
        room_id=owner.room_id,
        command_id=command_id,
        operation="room_edit",
        payload={"message_id": str(message_id), "expected_version": 1, "body": body},
        member_period_id=owner.period_id,
    )
    assert not replayed
    message = await db.get_one(RoomMessage, message_id)
    proof = await _inspect_revision(db, owner, receipt, message.id, message.thread_id, body, "edit")
    version = await append_message_version(
        db,
        owner.context,
        message=message,
        expected_version=1,
        body=proof.text,
        admission=proof,
        state="edited",
        receipt=receipt,
        policy_version=proof.policy.version,
        policy_semantic_digest=room_policy_semantic_digest(proof.policy),
        detector_version=proof.policy.detector_version,
        body_digest=admitted_room_text_digest(proof.scope, proof),
    )
    event = await append_event(
        db,
        owner.context,
        room_id=owner.room_id,
        origin_kind="command",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        kind="message.edited",
        policy_version=proof.policy.version,
        message_id=message.id,
        message_version=version.version,
    )
    await finish_command(
        db,
        receipt,
        {
            "messageId": str(message.id),
            "messageVersion": version.version,
            "threadId": str(message.thread_id),
        },
    )
    return event.seq


async def test_snapshot_and_watermark_share_a_committed_message_revision(
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with tenant_session(owner.context, maker=sessions) as create:
        original = await _post(create, owner, uuid4(), "Version one")
        await create.commit()

    async with (
        tenant_session(owner.context, maker=sessions) as reader,
        tenant_session(owner.context, maker=sessions) as editor,
    ):
        waiter = await editor.scalar(text("SELECT pg_backend_pid()"))
        assert waiter is not None
        async with snapshot_journal(reader, owner.context, room_id=owner.room_id) as horizon:
            assert horizon == original.seq == 1
            competing = asyncio.create_task(
                _edit(editor, owner, original.message_id, uuid4(), "Version two")
            )
            try:
                async with asyncio.timeout(5):
                    while not await reader.scalar(
                        text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:waiter))"),
                        {"waiter": waiter},
                    ):
                        if competing.done():
                            await competing
                            pytest.fail(
                                "The edit finished before the snapshot released its room lock"
                            )
                        await asyncio.sleep(0.01)
                [seen] = await journal_page(
                    reader,
                    owner.context,
                    room_id=owner.room_id,
                    after=0,
                    through=horizon,
                )
                assert seen.message_id == original.message_id and seen.message_version == 1
                current = await reader.scalar(
                    select(RoomMessage.current_version).where(RoomMessage.id == original.message_id)
                )
                assert current == 1
                text_at_snapshot = await reader.scalar(
                    select(RoomMessageVersion.body).where(
                        RoomMessageVersion.message_id == original.message_id,
                        RoomMessageVersion.version == seen.message_version,
                    )
                )
                assert text_at_snapshot == "Version one"
            except BaseException:
                competing.cancel()
                await asyncio.gather(competing, return_exceptions=True)
                raise
        await reader.commit()
        async with asyncio.timeout(5):
            assert await competing == 2
        await editor.commit()

    async with tenant_session(owner.context, maker=sessions) as current:
        with pytest.raises(AppError) as stale:
            await _edit(current, owner, original.message_id, uuid4(), "Based on version one")
        assert stale.value.status == 409
        await current.rollback()
        assert (
            await current.scalar(
                select(func.count())
                .select_from(RoomCommandReceipt)
                .where(RoomCommandReceipt.room_id == owner.room_id)
            )
            == 2
        )
        horizon = await journal_watermark(current, owner.context, room_id=owner.room_id)
        events = await journal_page(
            current, owner.context, room_id=owner.room_id, after=0, through=horizon
        )
        assert [(e.seq, e.message_version) for e in events] == [(1, 1), (2, 2)]
        assert (
            await current.scalars(
                select(RoomMessageVersion.body)
                .where(RoomMessageVersion.message_id == original.message_id)
                .order_by(RoomMessageVersion.version)
            )
        ).all() == ["Version one", "Version two"]


async def test_run_multiframe_replay_is_idempotent_by_origin_ordinal_and_frame(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as seed:
        graph = insert_work_graph(seed, lab.tenant_b)
    ctx = OrgContext(graph["organizations"], graph["tenants"], graph["users"])
    room_id = graph["rooms"]

    async def frame(
        db: AsyncSession, ordinal: int, index: int, *, private: bool = False
    ) -> RoomEvent:
        return await append_event(
            db,
            ctx,
            room_id=room_id,
            origin_kind="run",
            origin_id=graph["conversation_runs"],
            ordinal=ordinal,
            frame=index,
            kind="assignment.status",
            policy_version=POLICY,
            audience="requester" if private else "room",
            recipient_user_id=ctx.user_id if private else None,
            request_id=graph["room_requests"],
            assignment_id=graph["room_assignments"],
        )

    async with tenant_session(ctx, maker=sessions) as db:
        initial = [
            await frame(db, 8, 0),
            await frame(db, 8, 1, private=True),
            await frame(db, 9, 0),
        ]
        await db.commit()
        for event, replay in zip(
            initial,
            [await frame(db, 8, 0), await frame(db, 8, 1, private=True), await frame(db, 9, 0)],
            strict=True,
        ):
            assert replay.id == event.id and replay.seq == event.seq
        await db.commit()

    async with tenant_session(ctx, maker=sessions) as db:
        assert await journal_watermark(db, ctx, room_id=room_id) == 3
        with pytest.raises(AppError) as conflict:
            await frame(db, 8, 1)
        assert conflict.value.status == 409
        await db.rollback()
        events = await journal_page(db, ctx, room_id=room_id, after=0, through=3)
        assert [(e.ordinal, e.frame, e.seq, e.audience) for e in events] == [
            (8, 0, 1, "room"),
            (8, 1, 2, "requester"),
            (9, 0, 3, "room"),
        ]


async def test_committed_journal_survives_a_lost_wake_and_listener_reconnect(
    lab: RlsLab,
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listener_id = f"room-journal-{uuid4().hex}"
    listener = create_async_engine(
        async_url(lab.app_url),
        pool_size=1,
        max_overflow=0,
        connect_args={"server_settings": {"application_name": listener_id}},
    )
    monkeypatch.setattr(database, "engine", listener)
    monkeypatch.setattr(wake, "_RETRY_SECONDS", 0.5)

    async def wait_for_listener() -> None:
        async with asyncio.timeout(5):
            while not wake.listening():  # noqa: ASYNC110 -- observe the actual LISTEN state.
                await asyncio.sleep(0.01)

    try:
        wake.start()
        await wait_for_listener()
        key = f"room:{owner.room_id}"
        with wake.Waiter(key) as notification:
            async with tenant_session(owner.context, maker=sessions) as db:
                savepoint = await db.begin_nested()
                await _post(db, owner, uuid4(), "Discarded savepoint")
                await savepoint.rollback()
                await db.commit()
                assert not await notification.wait(0.1)
                first = await _post(db, owner, uuid4(), "Committed")
                assert first.seq == 1
                assert not await notification.wait(0.1)
                await db.commit()
                assert await notification.wait(3)
            # Disconnect only the dedicated listener of this temporary database.
            with lab.admin.begin() as admin:
                assert admin.scalar(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND application_name = :listener"
                    ),
                    {"listener": listener_id},
                )
            assert await notification.wait(3)
            await wake.close()
            assert not wake.listening()
            async with tenant_session(owner.context, maker=sessions) as db:
                missed = await _post(db, owner, uuid4(), "Missed wake")
                await db.commit()
                assert not await notification.wait(0.1)
            wake.start()
            await wait_for_listener()
            async with tenant_session(owner.context, maker=sessions) as db:
                resumed = await _post(db, owner, uuid4(), "Reconnected")
                await db.commit()
                assert await notification.wait(3)
                horizon = await journal_watermark(db, owner.context, room_id=owner.room_id)
                caught_up = await journal_page(
                    db,
                    owner.context,
                    room_id=owner.room_id,
                    after=first.seq,
                    through=horizon,
                )
                assert [e.id for e in caught_up] == [missed.event_id, resumed.event_id]
                assert [e.seq for e in caught_up] == [2, 3]
    finally:
        await wake.close()
        await listener.dispose()
