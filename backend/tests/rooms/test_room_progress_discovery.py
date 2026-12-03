"""Recover committed, unprojected Room positions only for the current running owner."""

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_events import stored_protocol_event
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.conversation_gate import JOURNAL_POLICY_VERSION, ROOM_OWNER_GENERATION
from app.conversation_gate.policy import GatePolicy
from app.database import bind_tenant
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEventChunk
from app.models.room_progress import RoomProgressSource
from app.services.conversation_stream_persistence import build_persist_callback
from app.services.room_progress_dispatcher import _candidates  # noqa: PLC2701
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@pytest.mark.usefixtures("room_share_sessions")
async def test_discovery_advances_only_after_a_current_room_worker_commits(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    monkeypatch.setattr(
        "app.services.room_progress_dispatcher.notify_room_progress", lambda *_: None
    )
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db)
    actor, run = rows.actor, rows.run
    policy = GatePolicy(tenant_id=actor.tenant_id, mode="off", surface="room_text")
    run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    fence = claim_run_owner(run, "room-discovery-worker")
    await db.commit()
    persist = build_persist_callback(rows.conversation.id, str(run.id), tenant=actor)

    def frame(seq: int, *, method: str = "messages") -> dict[str, Any]:
        event = stored_protocol_event(
            run_id=str(run.id),
            thread_id=str(rows.conversation.id),
            seq=seq,
            method=method,
            data={"event": "message-start", "role": "ai", "id": str(seq)},
        )
        return {**event, JOURNAL_POLICY_VERSION: policy.version}

    async def latest() -> MessageEventChunk:
        return (
            await db.scalars(
                select(MessageEventChunk)
                .where(MessageEventChunk.assistant_msg_id == str(run.id))
                .order_by(MessageEventChunk.seq_start.desc())
                .limit(1)
            )
        ).one()

    assert await _candidates(db, None) == []
    with run_fence_scope(fence):
        await persist([frame(0, method="lifecycle")])
    assert await _candidates(db, None) == []
    with run_fence_scope(fence):
        await persist([frame(1)])
    first = await latest()
    assert first.events[0][ROOM_OWNER_GENERATION] == fence.generation
    assert await _candidates(db, None) == [
        (run.id, fence.generation, actor.tenant_id, actor.org_id, actor.user_id, first.seq_end)
    ]
    assert await _candidates(db, run.id) == []

    db.add(
        RoomProgressSource(
            room_id=rows.room.id,
            org_id=actor.org_id,
            tenant_id=actor.tenant_id,
            progress_id=uuid4(),
            assignment_id=rows.assignment.id,
            request_id=rows.request.id,
            member_period_id=rows.period.id,
            run_id=run.id,
            conversation_id=rows.conversation.id,
            trace_id=first.message_event_id,
            owner_generation=fence.generation,
            ordinal=first.seq_end,
            frame=0,
            object_version=1,
            source_policy_version=policy.version,
            policy_version=policy.version,
            policy_semantic_digest="a" * 64,
            detector_version=policy.detector_version,
            digest_version="tenant-hmac-v1:fixture",
            prefix_digest="b" * 64,
        )
    )
    await db.commit()
    assert await _candidates(db, None) == []

    next_fence = claim_run_owner(run, "replacement")
    await db.commit()
    assert await _candidates(db, None) == []
    with run_fence_scope(next_fence):
        await persist([frame(2)])
    current = await latest()
    assert current.events[0][ROOM_OWNER_GENERATION] == next_fence.generation
    assert await _candidates(db, None) == [
        (
            run.id,
            next_fence.generation,
            actor.tenant_id,
            actor.org_id,
            actor.user_id,
            current.seq_end,
        )
    ]

    current.assistant_msg_id = str(uuid4())
    await db.commit()
    assert await _candidates(db, None) == []
    current.assistant_msg_id = str(run.id)
    run.metadata_json = {}
    await db.commit()
    assert await _candidates(db, None) == []

    run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    run.status, run.is_active = "completed", False
    await db.commit()
    assert await _candidates(db, None) == []


@pytest.mark.usefixtures("room_share_sessions")
async def test_private_chat_with_a_live_owner_has_no_room_progress_candidate(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    actor = unit_context(TEST_USER_ID)
    await bind_tenant(db, actor)
    conversation = await seed_conversation(db)
    policy = GatePolicy(tenant_id=actor.tenant_id, mode="off")
    run = ConversationRun(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        user_id=actor.user_id,
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        source="chat",
        run_source="CHAT",
        status="running",
        is_active=True,
        metadata_json={ADMISSION_METADATA_KEY: policy.to_snapshot()},
    )
    db.add(run)
    await db.flush()
    fence = claim_run_owner(run, "personal-chat-worker")
    await db.commit()
    event = stored_protocol_event(
        run_id=str(run.id),
        thread_id=str(conversation.id),
        seq=0,
        method="messages",
        data={"event": "message-start", "role": "ai", "id": "private"},
    )
    with run_fence_scope(fence):
        persist = build_persist_callback(conversation.id, str(run.id), tenant=actor)
        await persist([{**event, JOURNAL_POLICY_VERSION: policy.version}])
    chunk = (
        await db.scalars(
            select(MessageEventChunk).where(MessageEventChunk.assistant_msg_id == str(run.id))
        )
    ).one()
    assert ROOM_OWNER_GENERATION not in chunk.events[0]
    assert await _candidates(db, None) == []
