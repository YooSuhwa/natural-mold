"""Recover only committed, owner-checked prefixes while a Room model is still streaming."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.e2e_room_progress_script import ROOM_PROGRESS_EMAIL, ROOM_PROGRESS_PARTS
from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import stored_protocol_event
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import run_fence_scope
from app.conversation_gate.policy import GatePolicy
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEventChunk
from app.models.room_journal import RoomEvent
from app.models.room_progress import RoomProgressSource
from app.services import room_progress_dispatcher, room_progress_recovery
from app.services.conversation_stream_persistence import build_persist_callback
from app.services.room_progress_projection import read_approved_room_progress
from app.services.room_progress_recovery import recover_room_progress
from app.services.room_run_progress_source import RoomRunProgressSource
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_followup import _protect  # noqa: PLC2701
from tests.rooms.test_room_result_private_inputs import _bystander  # noqa: PLC2701
from tests.rooms.test_room_retry_versions import scene as base_scene
from tests.rooms.test_room_supplement_result_source import _Physical, physical  # noqa: PLC2701

__all__ = ["base_scene", "physical"]


@pytest.fixture
async def scene(base_scene: DirectWork) -> DirectWork:
    await _protect(base_scene, "redact")
    return base_scene


@dataclass
class _Streaming:
    physical: _Physical
    writer: ProtocolEventDelivery
    seq: int = 0
    notifications: list[tuple[OrgContext, UUID, int]] = field(default_factory=list)

    async def send(self, method: str, data: dict) -> None:
        source = self.physical
        with run_fence_scope(source.fence):
            await self.writer.emit(
                stored_protocol_event(
                    run_id=str(source.run),
                    thread_id=str(source.room.conversation_id),
                    seq=self.seq,
                    method=method,
                    data=data,
                )
            )
        self.seq += 1

    async def extend(self, *parts: str) -> None:
        for part in parts:
            await self.send(
                "messages",
                {
                    "event": "content-block-delta",
                    "id": "root-answer",
                    "index": 0,
                    "delta": {"type": "text-delta", "text": part},
                },
            )

    async def recover(self) -> UUID | None:
        p = self.physical
        return await recover_room_progress(p.scene.actor, p.run, p.fence.generation)


@pytest.fixture
async def stream(
    physical: _Physical,
    room_share_sessions: None,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_Streaming]:
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    with run_fence_scope(physical.fence):
        writer = ProtocolEventDelivery(
            run_id=str(physical.run),
            thread_id=str(physical.room.conversation_id),
            output_policy=physical.policy,
            persist_callback=build_persist_callback(
                physical.room.conversation_id,
                str(physical.run),
                tenant=physical.scene.actor,
            ),
        )
    state = _Streaming(physical, writer)
    monkeypatch.setattr(
        room_progress_dispatcher,
        "notify_room_progress",
        lambda actor, run, generation: state.notifications.append((actor, run, generation)),
    )
    await state.send("lifecycle", {"event": "running"})
    await state.send("messages", {"event": "message-start", "role": "ai", "id": "root-answer"})
    try:
        yield state
    finally:
        with run_fence_scope(physical.fence):
            await writer.close()


async def _rows(
    db: AsyncSession, physical: _Physical
) -> tuple[list[RoomProgressSource], list[RoomEvent]]:
    markers = list(
        await db.scalars(
            select(RoomProgressSource)
            .where(RoomProgressSource.run_id == physical.run)
            .order_by(RoomProgressSource.object_version)
        )
    )
    events = list(
        await db.scalars(
            select(RoomEvent)
            .where(
                RoomEvent.assignment_id == physical.room.assignment_id,
                RoomEvent.kind == "progress.updated",
            )
            .order_by(RoomEvent.seq)
        )
    )
    return markers, events


async def test_recovery_coalesces_checked_growing_prefix_and_only_requester_can_read(
    stream: _Streaming,
) -> None:
    p = stream.physical
    actor, room, generation = p.scene.actor, p.room, p.fence.generation
    assert await stream.recover() is None
    await stream.extend(*ROOM_PROGRESS_PARTS[:4])
    assert stream.notifications and all(
        (ctx.user_id, run, gen) == (actor.user_id, p.run, generation)
        for ctx, run, gen in stream.notifications
    )
    assert await recover_room_progress(actor, p.run, generation + 1) is None
    first = await stream.recover()
    assert first is not None
    await stream.recover()
    prior_wakes = list(stream.notifications)
    await stream.extend(*ROOM_PROGRESS_PARTS[4:], *ROOM_PROGRESS_PARTS[:2])
    # An old callback carries only a fenced run identity. The second drain sees
    # the latest committed source position, and redelivery cannot add new effects.
    notify_actor, run, gen = prior_wakes[0]
    second = await recover_room_progress(notify_actor, run, gen)
    assert second is not None and second != first
    await stream.recover()

    reader, authz = await _bystander(p.scene)
    await bind_request_authz(authz)
    assert await recover_room_progress(reader, p.run, generation) is None
    async with TestSession() as db:
        markers, events = await _rows(db, p)
        assert [m.id for m in markers] == [first, second]
        assert [m.object_version for m in markers] == [1, 2]
        assert [e.object_version for e in events] == [1, 2]
        assert markers[0].ordinal < markers[1].ordinal
        for mark, entry in zip(markers, events, strict=True):
            assert (mark.owner_generation, mark.member_period_id, mark.assignment_id) == (
                generation,
                room.member_period_id,
                room.assignment_id,
            )
            assert (
                entry.origin_kind,
                entry.origin_id,
                entry.ordinal,
                entry.frame,
                entry.audience,
                entry.recipient_user_id,
            ) == (
                "progress",
                mark.progress_id,
                mark.ordinal,
                mark.frame,
                "requester",
                actor.user_id,
            )
            assert not any(
                col.name in {"body", "text", "prefix", "answer"} for col in mark.__table__.columns
            )
            assert (
                await read_approved_room_progress(
                    db, reader, room.assignment_id, entry, p.policy, authz=authz
                )
                is None
            )
        first_view = await read_approved_room_progress(
            db, actor, room.assignment_id, events[0], p.policy, authz=authz
        )
        next_view = await read_approved_room_progress(
            db, actor, room.assignment_id, events[1], p.policy, authz=authz
        )
        assert first_view and next_view
        assert first_view.id == next_view.id == markers[0].progress_id
        assert next_view.body.startswith(first_view.body) and len(next_view.body) > len(
            first_view.body
        )
        assert ROOM_PROGRESS_EMAIL not in next_view.body
        # Verify committed private storage too: no split address is ever assembled there.
        chunks = list(
            await db.scalars(
                select(MessageEventChunk.events)
                .where(MessageEventChunk.conversation_id == room.conversation_id)
                .order_by(MessageEventChunk.seq_start)
            )
        )
        stored_parts = [
            delta["text"]
            for chunk in chunks
            for saved in chunk
            if isinstance(data := saved.get("data"), dict)
            and isinstance(delta := data.get("delta"), dict)
            and isinstance(delta.get("text"), str)
        ]
        assert stored_parts and ROOM_PROGRESS_EMAIL not in "".join(stored_parts)
        run = await db.get_one(ConversationRun, p.run)
        assert run.status == "running" and run.is_active


async def test_progress_source_rollback_and_late_generation_leave_no_room_effect(
    stream: _Streaming,
) -> None:
    p = stream.physical
    await stream.extend(*ROOM_PROGRESS_PARTS[:4])
    async with TestSession.begin() as db:
        await db.execute(
            text("""
            CREATE TRIGGER reject_room_progress BEFORE INSERT ON room_events
            WHEN NEW.kind='progress.updated' BEGIN SELECT RAISE(ABORT, 'progress write fault'); END
        """)
        )
    with pytest.raises(IntegrityError, match="progress write fault"):
        await stream.recover()
    async with TestSession.begin() as db:
        assert await _rows(db, p) == ([], [])
        await db.execute(text("DROP TRIGGER reject_room_progress"))
    settled = await stream.recover()
    assert settled is not None
    async with TestSession.begin() as db:
        run = await db.get_one(ConversationRun, p.run)
        run.owner_generation += 1
        run.owner_token = uuid4()
    assert await stream.recover() is None
    assert await recover_room_progress(p.scene.actor, p.run, p.fence.generation + 1) is None
    async with TestSession() as db:
        markers, events = await _rows(db, p)
        assert [marker.id for marker in markers] == [settled] and len(events) == 1


async def test_slow_authorized_source_cannot_replace_a_newer_committed_version(
    stream: _Streaming, monkeypatch: pytest.MonkeyPatch
) -> None:
    await stream.extend(*ROOM_PROGRESS_PARTS[:3])
    entered, release = asyncio.Event(), asyncio.Event()
    inspect = room_progress_recovery.checked_room_progress_text
    captured: list[int] = []

    async def inspect_interleaved(policy: GatePolicy, source: RoomRunProgressSource) -> str | None:
        safe = await inspect(policy, source)
        assert safe
        captured.append(source.ordinal)
        if len(captured) == 1:
            entered.set()
            await release.wait()
        return safe

    monkeypatch.setattr(room_progress_recovery, "checked_room_progress_text", inspect_interleaved)
    async with asyncio.timeout(12), asyncio.TaskGroup() as group:
        old = group.create_task(stream.recover())
        await entered.wait()
        await stream.extend(*ROOM_PROGRESS_PARTS[3:8])
        latest = await stream.recover()
        assert latest is not None
        release.set()
        await old
    assert len(captured) == 2 and captured[0] < captured[1]
    async with TestSession() as db:
        markers, entries = await _rows(db, stream.physical)
        assert [(m.id, m.ordinal, m.object_version) for m in markers] == [(latest, captured[-1], 1)]
        assert [(e.ordinal, e.object_version) for e in entries] == [(captured[-1], 1)]


async def test_writer_does_not_notify_recovery_of_an_uncommitted_prefix(stream: _Streaming) -> None:
    p = stream.physical
    await stream.extend(*ROOM_PROGRESS_PARTS[:3])
    before = list(stream.notifications)
    assert before
    async with TestSession.begin() as db:
        run = await db.get_one(ConversationRun, p.run)
        cursor = run.last_event_id
        prior_chunks = list(
            await db.scalars(
                select(MessageEventChunk.id)
                .where(MessageEventChunk.conversation_id == p.room.conversation_id)
                .order_by(MessageEventChunk.seq_start)
            )
        )
        await db.execute(
            text("""
            CREATE TRIGGER reject_progress_chunk BEFORE INSERT ON message_event_chunks
            BEGIN SELECT RAISE(ABORT, 'source commit fault'); END
        """)
        )
    with pytest.raises(IntegrityError, match="source commit fault"):
        await stream.extend(ROOM_PROGRESS_PARTS[4])
    assert stream.notifications == before
    async with TestSession() as db:
        assert (await db.get_one(ConversationRun, p.run)).last_event_id == cursor
        after = list(
            await db.scalars(
                select(MessageEventChunk.id)
                .where(MessageEventChunk.conversation_id == p.room.conversation_id)
                .order_by(MessageEventChunk.seq_start)
            )
        )
        assert after == prior_chunks
        assert await _rows(db, p) == ([], [])
