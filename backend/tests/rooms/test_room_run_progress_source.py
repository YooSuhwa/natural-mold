"""Read only checked native text committed by the current physical Room worker."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import stored_protocol_event
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.conversation_gate import JOURNAL_POLICY_VERSION, ROOM_OWNER_GENERATION
from app.conversation_gate.korean_detector import _version
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.database import bind_tenant
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.message_event import MessageEvent, MessageEventChunk
from app.models.model import Model
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES
from app.services.conversation_stream_persistence import build_persist_callback
from app.services.room_run_progress_source import (
    RoomRunProgressSource,
    load_room_run_progress_source,
)
from app.services.room_run_result_source import load_room_run_result_source
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_supplement_result_source import _dispatch, _Physical, physical, scene

__all__ = ["physical", "scene"]

_PROSE = "The weather is pleasant today. " * 12


@pytest.fixture(autouse=True)
def progress_wake(monkeypatch: pytest.MonkeyPatch) -> Mock:
    # This suite examines the committed source before the independent recovery consumer runs.
    wake = Mock()
    monkeypatch.setattr("app.services.room_progress_dispatcher.notify_room_progress", wake)
    return wake


@dataclass
class _Stream:
    rows: ExecutionRows
    fence: RunFence
    writer: ProtocolEventDelivery
    seq: int = 0

    async def emit(self, data: dict[str, Any], method: str = "messages") -> None:
        await self.writer.emit(
            stored_protocol_event(
                run_id=str(self.rows.run.id),
                thread_id=str(self.rows.conversation.id),
                seq=self.seq,
                method=method,
                data=data,
                timestamp="2001-01-01T00:00:00+00:00",
            )
        )
        self.seq += 1

    async def delta(self, text: str) -> None:
        await self.emit(
            {
                "event": "content-block-delta",
                "index": 0,
                "id": "reply",
                "delta": {"type": "text-delta", "text": text},
            }
        )

    async def read(
        self,
        db: AsyncSession,
        *,
        assignment: UUID | None = None,
        generation: int | None = None,
        trace_id: UUID | None = None,
        ordinal: int | None = None,
        frame: int | None = None,
    ) -> RoomRunProgressSource | None:
        return await load_room_run_progress_source(
            db,
            run_id=self.rows.run.id,
            assignment_id=self.rows.assignment.id if assignment is None else assignment,
            owner_generation=self.fence.generation if generation is None else generation,
            trace_id=trace_id,
            ordinal=ordinal,
            frame=frame,
        )

    async def chunks(self, db: AsyncSession) -> list[MessageEventChunk]:
        return list(
            await db.scalars(
                select(MessageEventChunk)
                .where(MessageEventChunk.assistant_msg_id == str(self.rows.run.id))
                .order_by(MessageEventChunk.seq_start)
            )
        )


@asynccontextmanager
async def _open(
    db: AsyncSession, policy: GatePolicy, rows: ExecutionRows | None = None
) -> AsyncIterator[_Stream]:
    await bind_tenant(db, unit_context(TEST_USER_ID) if rows is None else rows.actor)
    if rows is None:
        rows = await seed_unit_room_execution(db)
    assert rows.run.tenant_id == policy.tenant_id
    rows.run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    fence = claim_run_owner(rows.run, "progress-source-worker")
    await db.commit()
    with run_fence_scope(fence):
        rid, cid = str(rows.run.id), rows.conversation.id
        # The worker's ordinary callback locks the live generation and commits each
        # checked frame. The shared SQLite fixture supplies its session factory.
        writer = ProtocolEventDelivery(
            run_id=rid,
            thread_id=str(cid),
            output_policy=policy,
            persist_callback=build_persist_callback(cid, rid, tenant=rows.actor),
        )
        stream = _Stream(rows, fence, writer)
        try:
            await stream.emit({"event": "running"}, "lifecycle")
            await stream.emit({"event": "message-start", "role": "ai", "id": "reply"})
            yield stream
        finally:
            await writer.close()


_POLICY = GatePolicy(
    unit_context(TEST_USER_ID).tenant_id, "enforce", configured_mode="enforce", surface="room_text"
)


async def test_checked_prefix_is_bound_to_its_committed_position_and_generation(
    db: AsyncSession, progress_wake: Mock
) -> None:
    async with _open(db, _POLICY) as stream:
        assert await stream.read(db) is None
        await stream.delta(_PROSE)
        first = await stream.read(db)
        assert first is not None
        assert _PROSE.startswith(first.body) and 0 < len(first.body) < len(_PROSE)
        latest = (await stream.chunks(db))[-1]
        assert (first.trace_id, first.ordinal, first.frame) == (
            latest.message_event_id,
            latest.seq_end,
            0,
        )
        assert first.created_at.replace(tzinfo=None) == latest.created_at
        assert first.source_policy_version == _POLICY.version
        assert first.source_policy_semantic_digest == room_policy_semantic_digest(_POLICY)
        assert first.owner_generation == stream.fence.generation
        progress_wake.assert_any_call(
            stream.fence.tenant, stream.rows.run.id, first.owner_generation
        )
        assert latest.events[0][ROOM_OWNER_GENERATION] == first.owner_generation
        assert latest.events[0][JOURNAL_POLICY_VERSION] == first.source_policy_version

        await stream.delta(_PROSE + "opaque.example@company.invalid")
        second = await stream.read(db)
        assert second is not None
        assert second.trace_id == first.trace_id and second.ordinal > first.ordinal
        assert second.body.startswith(first.body) and len(second.body) > len(first.body)
        assert (_PROSE * 2).startswith(second.body)
        await stream.emit(
            {"messages": [{"type": "human", "content": "Private root checkpoint contents"}]},
            method="values",
        )
        assert await stream.read(db) == second
        assert (
            await stream.read(db, trace_id=first.trace_id, ordinal=first.ordinal, frame=0) == first
        )
        assert await stream.read(db, trace_id=uuid4(), ordinal=first.ordinal, frame=0) is None
        assert (
            await stream.read(db, trace_id=first.trace_id, ordinal=first.ordinal, frame=1) is None
        )
        assert await stream.read(db, assignment=uuid4()) is None
        assert await stream.read(db, generation=first.owner_generation + 1) is None

        replacement = claim_run_owner(stream.rows.run, "replacement-worker")
        await db.commit()
        assert await stream.read(db) is None
        assert await stream.read(db, generation=replacement.generation) is None
        assert (
            await stream.read(db, trace_id=first.trace_id, ordinal=first.ordinal, frame=0) == first
        )
        assert (
            await stream.read(
                db,
                generation=replacement.generation,
                trace_id=first.trace_id,
                ordinal=first.ordinal,
                frame=0,
            )
            is None
        )


async def test_export_checks_current_physical_owner_credentials(db: AsyncSession) -> None:
    async with _open(db, _POLICY) as stream:
        await stream.delta(_PROSE)
        historical = await stream.read(db)
        assert historical is not None and "pleasant" in historical.body
        model = await db.get_one(Model, stream.rows.agent.model_id)
        model.base_url = "https://test:pleasant@example.invalid"
        await db.commit()
        current = await stream.read(db)
        assert current is not None
        assert current.body == historical.body.replace("pleasant", "<redacted>")
        assert (current.trace_id, current.ordinal, current.frame) == (
            historical.trace_id,
            historical.ordinal,
            historical.frame,
        )


@pytest.mark.parametrize("protection", ["complete", "block", "strict"])
async def test_full_inspection_releases_no_progress_before_final_result(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, protection: str
) -> None:
    inspected: list[str] = []
    policy = replace(_POLICY, output_hold="complete")
    if protection == "block":
        policy = replace(_POLICY, action="block")
    elif protection == "strict":
        version = _version(True, "http://127.0.0.1:9444")
        policy = replace(_POLICY, required_detector="kr_model", detector_version=version)

        # Only the external sidecar is substituted. The native gate still selects
        # its strict hold and inspects the complete output at message finish.
        async def no_findings(text: str, detector_version: str) -> list[Any]:
            assert detector_version == version
            inspected.append(text)
            return []

        monkeypatch.setattr("app.conversation_gate.ingress.required_findings", no_findings)

    async with _open(db, policy) as stream:
        await stream.delta(_PROSE)
        assert await stream.read(db) is None
        assert all(_PROSE[:50] not in str(chunk.events) for chunk in await stream.chunks(db))
        await stream.emit({"event": "message-finish", "id": "reply"})
        await stream.emit({"event": "completed"}, "lifecycle")
        trace = await db.get_one(MessageEvent, (await stream.chunks(db))[-1].message_event_id)
        trace.status = "completed"
        stream.rows.run.status, stream.rows.run.is_active = "completed", False
        await db.commit()
        assert await stream.read(db) is None
        final = await load_room_run_result_source(
            db, run_id=stream.rows.run.id, assignment_id=stream.rows.assignment.id
        )
        assert final is not None and final.body == _PROSE
        if protection == "strict":
            assert _PROSE in inspected


@pytest.mark.parametrize(
    "damage",
    [
        "missing-policy",
        "missing-source-pin",
        "missing-generation",
        "foreign-physical",
        "child",
        "reasoning",
        "unknown-custom",
        "oversized",
    ],
)
async def test_rejects_unproven_native_source(db: AsyncSession, damage: str) -> None:
    async with _open(db, _POLICY) as stream:
        await stream.delta(_PROSE)
        assert await stream.read(db) is not None
        chunk = (await stream.chunks(db))[-1]
        event = dict(chunk.events[0])
        if damage == "missing-policy":
            stream.rows.run.metadata_json = {}
        elif damage == "missing-source-pin":
            del event[JOURNAL_POLICY_VERSION]
        elif damage == "missing-generation":
            del event[ROOM_OWNER_GENERATION]
        elif damage == "foreign-physical":
            event["run_id"] = str(uuid4())
        elif damage == "child":
            event["namespace"] = ["tools:child"]
        elif damage == "unknown-custom":
            event.update(
                method="custom", data={"name": "unrecognized", "data": {"body": "private"}}
            )
        elif damage == "reasoning":
            event["data"] = {
                **event["data"],
                "delta": {"type": "reasoning-delta", "text": "hidden"},
            }
        elif damage == "oversized":
            event["data"] = {
                **event["data"],
                "delta": {"type": "text-delta", "text": "글" * (MAX_QUEUE_INPUT_BYTES // 3 + 1)},
            }
        chunk.events = [event]
        await db.commit()
        assert await stream.read(db) is None


@pytest.mark.parametrize("matches_reply", [True, False])
async def test_second_reply_prefix_needs_the_confirmed_supplement_call(
    physical: _Physical, matches_reply: bool
) -> None:
    first, reply = "original-answer", "checked-revision"
    await _dispatch(physical, previously_answered={first}, reply_id=reply)
    selected = reply if matches_reply else "unconfirmed-revision"
    room = physical.room
    run, conversation = str(physical.run), str(room.conversation_id)
    with run_fence_scope(physical.fence):
        writer = ProtocolEventDelivery(
            run_id=run,
            thread_id=conversation,
            output_policy=physical.policy,
            persist_callback=build_persist_callback(
                room.conversation_id, run, tenant=physical.scene.actor
            ),
        )
        try:
            frames = [
                ("lifecycle", {"event": "running"}),
                ("messages", {"type": "ai", "id": first, "content": "Private earlier answer."}),
                ("messages", {"event": "message-start", "role": "ai", "id": selected}),
                (
                    "messages",
                    {
                        "id": selected,
                        "event": "content-block-delta",
                        "index": 0,
                        "delta": {"type": "text-delta", "text": _PROSE},
                    },
                ),
            ]
            for seq, (method, data) in enumerate(frames):
                await writer.emit(
                    stored_protocol_event(
                        run_id=run, thread_id=conversation, method=method, seq=seq, data=data
                    )
                )
        finally:
            await writer.close()
    async with TestSession() as db:
        result = await load_room_run_progress_source(
            db,
            run_id=physical.run,
            assignment_id=room.assignment_id,
            owner_generation=physical.fence.generation,
        )
    if matches_reply:
        assert result is not None and result.body and _PROSE.startswith(result.body)
    else:
        assert result is None
