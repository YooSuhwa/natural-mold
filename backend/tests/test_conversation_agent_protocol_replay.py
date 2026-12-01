from __future__ import annotations

import uuid
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import event_names
from app.agent_runtime.offload_storage_types import OffloadKind, logical_offload_id
from app.agent_runtime.protocol_events import (
    protocol_event_cursor,
    resequence_protocol_events,
    stored_custom_protocol_event,
    stored_protocol_event,
)
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.user import User
from app.routers.conversation_agent_protocol_replay import (
    _events_after_cursor,
    load_protocol_events,
    protocol_replay_generator,
)
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID


async def _seed_conversation(db: AsyncSession) -> Conversation:
    user = await db.get(User, TEST_USER_ID)
    if user is None:
        user = User(id=TEST_USER_ID, email="protocol-replay@test.dev", name="Replay")
        db.add(user)

    await db.flush()
    await ensure_unit_scope(
        db, CurrentUser(id=TEST_USER_ID, email="fixture-replay@test.dev", name="Fixture")
    )
    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()

    agent = Agent(
        user_id=user.id,
        name="Replay Agent",
        system_prompt="You are helpful.",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()

    conversation = Conversation(
        agent_id=agent.id,
        title="Replay Conversation",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(conversation)
    await db.commit()
    return conversation


@pytest.mark.asyncio
async def test_protocol_replay_delivers_named_custom_event_after_numeric_cursor() -> None:
    run_id = "run-with-monotonic-seq"
    thread_id = "thread-with-monotonic-seq"
    first_message = stored_protocol_event(
        run_id=run_id,
        thread_id=thread_id,
        seq=1,
        method="messages",
        data={"chunk": "first"},
    )
    usage_event_id = f"{first_message['id']}:usage"
    usage_event = stored_custom_protocol_event(
        run_id=run_id,
        thread_id=thread_id,
        seq=2,
        name="usage",
        payload={
            "run_id": run_id,
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "cache_creation_tokens": 0,
            "cache_read_tokens": 0,
        },
        event_id=usage_event_id,
        id=usage_event_id,
    )
    second_message = stored_protocol_event(
        run_id=run_id,
        thread_id=thread_id,
        seq=3,
        method="messages",
        data={"chunk": "second"},
    )

    chunks = [
        chunk
        async for chunk in protocol_replay_generator(
            [first_message, usage_event, second_message],
            {"channels": ["custom:usage"]},
            after_id="1",
        )
    ]

    body = "".join(chunks)
    assert '"method":"custom"' in body
    assert '"name":"usage"' in body
    assert '"prompt_tokens":1' in body
    assert "first" not in body


@pytest.mark.asyncio
async def test_protocol_replay_projects_run_local_sequences_to_thread_sequence(
    db: AsyncSession,
) -> None:
    conversation = await _seed_conversation(db)
    first_run_id = uuid.uuid4().hex
    second_run_id = uuid.uuid4().hex
    db.add_all(
        [
            MessageEvent(
                conversation_id=conversation.id,
                assistant_msg_id=first_run_id,
                events=[
                    stored_protocol_event(
                        run_id=first_run_id,
                        thread_id=str(conversation.id),
                        seq=1,
                        method="messages",
                        data={"chunk": "first-run-1"},
                    ),
                    stored_protocol_event(
                        run_id=first_run_id,
                        thread_id=str(conversation.id),
                        seq=2,
                        method="messages",
                        data={"chunk": "first-run-2"},
                    ),
                ],
                status="completed",
            ),
            MessageEvent(
                conversation_id=conversation.id,
                assistant_msg_id=second_run_id,
                events=[
                    stored_protocol_event(
                        run_id=second_run_id,
                        thread_id=str(conversation.id),
                        seq=1,
                        method="messages",
                        data={"chunk": "second-run-1"},
                    )
                ],
                status="completed",
            ),
        ]
    )
    await db.commit()

    events = await load_protocol_events(db, conversation.id, context=unit_context(TEST_USER_ID))
    chunks = [
        chunk
        async for chunk in protocol_replay_generator(
            events,
            {"channels": ["messages"], "since": 2},
            after_id=None,
        )
    ]

    body = "".join(chunks)
    assert "second-run-1" in body
    assert "first-run-1" not in body
    assert "first-run-2" not in body


def test_protocol_replay_cursor_distinguishes_run_local_auto_ids() -> None:
    first_run = stored_protocol_event(
        run_id="run-a",
        thread_id="thread-1",
        seq=1,
        method="messages",
        data={"chunk": "first"},
    )
    second_run = stored_protocol_event(
        run_id="run-b",
        thread_id="thread-1",
        seq=1,
        method="messages",
        data={"chunk": "second"},
    )
    live_cursor_after_second = protocol_event_cursor(second_run)
    replay_events = resequence_protocol_events([first_run, second_run])

    assert list(_events_after_cursor(replay_events, live_cursor_after_second)) == []


@pytest.mark.asyncio
async def test_protocol_replay_projects_legacy_terminal_events(
    db: AsyncSession,
) -> None:
    conversation = await _seed_conversation(db)
    run_id = uuid.uuid4().hex
    db.add(
        MessageEvent(
            conversation_id=conversation.id,
            assistant_msg_id=run_id,
            events=[
                {
                    "id": f"{run_id}-1",
                    "event": event_names.MESSAGE_END,
                    "data": {"content": "", "usage": {}, "status": "canceled"},
                },
                {
                    "id": f"{run_id}-stale",
                    "event": event_names.STALE,
                    "data": {
                        "reason": "run_worker_lost",
                        "run_id": run_id,
                        "last_event_id": f"{run_id}-1",
                    },
                },
            ],
            last_event_id=f"{run_id}-stale",
            status="completed",
        )
    )
    await db.commit()

    events = await load_protocol_events(db, conversation.id, context=unit_context(TEST_USER_ID))
    chunks = [
        chunk
        async for chunk in protocol_replay_generator(
            events,
            {"channels": ["lifecycle", "custom:stale"]},
            after_id=None,
        )
    ]
    body = "".join(chunks)

    assert '"method":"lifecycle"' in body
    assert '"status":"canceled"' in body
    assert '"status":"error"' in body
    assert '"method":"custom"' in body
    assert '"name":"stale"' in body
    assert "run_worker_lost" in body


@pytest.mark.asyncio
async def test_legacy_replay_projects_offload_paths_without_rewriting_the_trace(
    db: AsyncSession,
) -> None:
    """Legacy traces expose logical IDs without altering the stored event."""

    conversation = await _seed_conversation(db)
    run_id = uuid.uuid4().hex
    scope = f"/.moldy-offload/{'a' * 32}/{'b' * 32}/{'c' * 32}"
    history_path = f"{scope}/conversation_history/session_0123456789abcdef0123456789abcdef.md"
    spill_path = f"{scope}/large_tool_results/tool-call_json"
    configured_secret = "replay-configured-secret-42"
    legacy_data = {
        "content": (f"history={history_path}; spill={spill_path}; credential={configured_secret}"),
        "paths": [history_path, spill_path],
        "_summarization_event": {"file_path": history_path, "cutoff_index": 4},
        "status": "completed",
    }
    memory_data = {
        "id": "replay-proposal-1",
        "scope": "user",
        "content": "replay-private-memory-body",
        "reason": "replay-private-memory-reason",
    }
    record = MessageEvent(
        conversation_id=conversation.id,
        assistant_msg_id=run_id,
        events=[
            {"id": f"{run_id}-1", "event": event_names.MESSAGE_END, "data": legacy_data},
            {"id": f"{run_id}-2", "event": event_names.MEMORY_PROPOSED, "data": memory_data},
        ],
        last_event_id=f"{run_id}-2",
        status="completed",
    )
    db.add(record)
    await db.commit()

    protocol_events = await load_protocol_events(
        db, conversation.id, secret_values={configured_secret}, context=unit_context(TEST_USER_ID)
    )
    protocol_wire = "".join(
        [
            chunk
            async for chunk in protocol_replay_generator(
                protocol_events,
                {},
                after_id=None,
            )
        ]
    )
    history_id = logical_offload_id(OffloadKind.HISTORY, history_path)
    spill_id = logical_offload_id(OffloadKind.SPILL, spill_path)
    assert configured_secret not in protocol_wire
    assert history_path not in protocol_wire
    assert spill_path not in protocol_wire
    assert "/.moldy-offload/" not in protocol_wire
    assert "/.moldy-internal/offload/" not in protocol_wire
    assert "conversation_history" not in protocol_wire
    assert "large_tool_results" not in protocol_wire
    assert "file_path" not in protocol_wire
    assert history_id in protocol_wire
    assert spill_id not in protocol_wire
    assert "internal_reference_redacted" in protocol_wire
    assert "replay-private-memory-body" not in protocol_wire
    assert "replay-private-memory-reason" not in protocol_wire

    assert record.events == [
        {"id": f"{run_id}-1", "event": event_names.MESSAGE_END, "data": legacy_data},
        {"id": f"{run_id}-2", "event": event_names.MEMORY_PROPOSED, "data": memory_data},
    ]
