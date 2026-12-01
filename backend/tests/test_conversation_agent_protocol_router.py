from __future__ import annotations

import uuid
from datetime import UTC, datetime
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime
from typing import Any
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import event_names
from app.agent_runtime.event_broker import BrokeredEvent
from app.agent_runtime.runtime_policy import (
    RuntimePolicySnapshotError,
    resolve_runtime_policy,
    runtime_policy_to_json,
)
from app.auth.jwt import create_access_token
from app.config import settings
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.model import Model
from app.models.user import User
from app.routers.conversation_agent_protocol_runtime import protocol_events_from_broker
from app.routers.conversation_agent_protocol_state_snapshot import project_todo_policy_values
from app.services import trace_storage
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
)
from tests.conftest import TEST_USER_ID


async def _seed_conversation(
    db: AsyncSession,
    *,
    user_id: uuid.UUID = TEST_USER_ID,
) -> Conversation:
    user = await db.get(User, user_id)
    if user is None:
        user = User(id=user_id, email=f"{user_id.hex[:8]}@test.dev", name="Test")
        db.add(user)

    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()

    agent = Agent(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=user.id,
        name="Protocol Agent",
        system_prompt="You are helpful.",
        model_id=model.id,
    )
    db.add(agent)
    await db.flush()

    await ensure_unit_scope(db, CurrentUser(id=agent.user_id, email="test@test.com", name="Test"))
    conversation = Conversation(
        agent_id=agent.id,
        title="Protocol Conversation",
        user_id=agent.user_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.commit()
    return conversation


async def _store_conversation_todo_policy(
    db: AsyncSession,
    conversation: Conversation,
    *,
    enabled: bool,
) -> None:
    resolved = resolve_runtime_policy({"version": 1, "todo": {"enabled": enabled}})
    conversation.runtime_policy_snapshot = runtime_policy_to_json(resolved.effective)
    conversation.runtime_policy_version = resolved.effective.version
    conversation.runtime_policy_hash = resolved.policy_hash
    conversation.runtime_policy_source = resolved.source
    await db.commit()


def test_todo_policy_projection_rejects_invalid_conversation_snapshot() -> None:
    # Given an incomplete persisted policy tuple.
    conversation = Conversation(
        agent_id=uuid.uuid4(),
        title="Invalid policy",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        agent_name_snapshot="Fixture agent",
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    conversation.runtime_policy_snapshot = {"version": 1}
    conversation.runtime_policy_version = 1
    conversation.runtime_policy_hash = "not-a-runtime-policy-hash"
    conversation.runtime_policy_source = "stored"

    # When state egress resolves the immutable conversation snapshot.
    with pytest.raises(RuntimePolicySnapshotError):
        project_todo_policy_values(conversation, {"todos": [{"id": "stale"}]})


def test_todo_policy_projection_preserves_server_owned_snapshot() -> None:
    # Given the server-owned default snapshot that always has Todo enabled.
    resolved = resolve_runtime_policy(None)
    conversation = Conversation(
        agent_id=uuid.uuid4(),
        title="Server policy",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        agent_name_snapshot="Fixture agent",
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    conversation.runtime_policy_snapshot = runtime_policy_to_json(resolved.effective)
    conversation.runtime_policy_version = resolved.effective.version
    conversation.runtime_policy_hash = resolved.policy_hash
    conversation.runtime_policy_source = "server_owned"
    values = {"todos": [{"id": "server-todo"}]}

    # When protocol state is projected.
    projected = project_todo_policy_values(conversation, values)

    # Then server-owned Todo state remains available.
    assert projected == values


@pytest.mark.asyncio
async def test_ag_ui_snapshot_requires_authentication(raw_client: AsyncClient) -> None:
    conversation_id = uuid.uuid4()

    response = await raw_client.get(f"/api/conversations/{conversation_id}/ag-ui/snapshot")

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_ag_ui_snapshot_hides_conversations_owned_by_another_user(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    await _seed_conversation(db)
    conversation = await _seed_conversation(db, user_id=uuid.uuid4())
    client.cookies.set(settings.cookie_name_access, create_access_token(TEST_USER_ID))

    response = await client.get(f"/api/conversations/{conversation.id}/ag-ui/snapshot")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"


@pytest.mark.asyncio
async def test_ag_ui_snapshot_omits_todos_from_disabled_stored_policy(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a stored explicit-off conversation with an old checkpoint Todo value.
    conversation = await _seed_conversation(db)
    await _store_conversation_todo_policy(db, conversation, enabled=False)
    agent = await db.get(Agent, conversation.agent_id)
    assert agent is not None
    agent.runtime_policy = {"version": 1, "todo": {"enabled": True}}
    await db.commit()
    checkpoint_values = {
        "messages": [HumanMessage(id="stale-user", content="keep the message")],
        "todos": [{"id": "stale-todo", "content": "do not expose", "status": "pending"}],
    }

    class _FakeCheckpointer:
        async def alist(self, _config: dict[str, Any]) -> Any:
            yield type(
                "CheckpointTuple",
                (),
                {
                    "config": {"configurable": {"checkpoint_id": "ck-stale"}},
                    "parent_config": None,
                    "checkpoint": {"channel_values": checkpoint_values},
                },
            )()

        async def aget_tuple(self, _config: dict[str, Any]) -> Any:
            return type(
                "CheckpointTuple",
                (),
                {
                    "config": {"configurable": {"checkpoint_id": "ck-stale"}},
                    "checkpoint": {"channel_values": checkpoint_values},
                    "pending_writes": [],
                },
            )()

    monkeypatch.setattr(
        "app.agent_runtime.checkpointer.get_checkpointer", lambda: _FakeCheckpointer()
    )
    client.cookies.set(settings.cookie_name_access, create_access_token(conversation.user_id))
    base = f"/api/conversations/{conversation.id}/ag-ui"
    snapshot = await client.get(f"{base}/snapshot")
    history = await client.get(f"{base}/history-page")
    assert snapshot.status_code == history.status_code == 200
    assert snapshot.json()["todos"] == []
    assert snapshot.json()["messages"][0]["content"] == "keep the message"
    assert "do not expose" not in history.text
    assert "keep the message" in history.text
    assert checkpoint_values["todos"][0]["content"] == "do not expose"


@pytest.mark.asyncio
async def test_ag_ui_reads_checkpoint_messages_in_snapshot_and_history(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    from langchain_core.messages import AIMessage, HumanMessage

    conversation = await _seed_conversation(db)
    messages = [
        HumanMessage(content="Hello", id=str(uuid.uuid4())),
        AIMessage(content="Hi", id=str(uuid.uuid4())),
    ]

    async def alist(_config: Any) -> Any:
        yield type(
            "CheckpointTuple",
            (),
            {
                "config": {"configurable": {"checkpoint_id": "ck1"}},
                "parent_config": None,
                "checkpoint": {"channel_values": {"messages": messages}},
            },
        )()

    client.cookies.set(settings.cookie_name_access, create_access_token(conversation.user_id))
    base = f"/api/conversations/{conversation.id}/ag-ui"
    with patch("app.agent_runtime.checkpointer.get_checkpointer") as get_cp:
        get_cp.return_value.alist = alist
        state = await client.get(f"{base}/snapshot")
        history = await client.get(f"{base}/history-page")
    assert state.status_code == history.status_code == 200
    assert state.json()["checkpointId"] == "ck1"
    messages = state.json()["messages"]
    assert [(row["role"], row["content"]) for row in messages] == [
        ("user", "Hello"),
        ("assistant", "Hi"),
    ]
    assert history.json()["history"]["messages"] == messages


@pytest.mark.asyncio
async def test_ag_ui_snapshot_reads_legacy_trace_when_root_checkpoint_is_empty(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    conversation = await _seed_conversation(db)
    run_id = str(uuid.uuid4())
    await trace_storage.append_events(
        db,
        conversation_id=conversation.id,
        assistant_msg_id=run_id,
        events_chunk=[
            {
                "id": f"{run_id}-1",
                "event": event_names.MESSAGE_START,
                "data": {
                    "id": run_id,
                    "role": "assistant",
                    "input": {
                        "messages": [
                            {"role": "user", "content": "legacy hello", "id": "legacy-user-1"}
                        ]
                    },
                },
            },
            {
                "id": f"{run_id}-2",
                "event": event_names.CONTENT_DELTA,
                "data": {"delta": "legacy hi"},
            },
            {
                "id": f"{run_id}-3",
                "event": event_names.MESSAGE_END,
                "data": {
                    "content": "legacy hi",
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                    "status": "completed",
                },
            },
        ],
        status="completed",
    )
    await db.commit()

    client.cookies.set(settings.cookie_name_access, create_access_token(conversation.user_id))
    with patch("app.agent_runtime.checkpointer.get_checkpointer", return_value=InMemorySaver()):
        response = await client.get(f"/api/conversations/{conversation.id}/ag-ui/snapshot")
    assert response.status_code == 200, response.text
    assert [(message["role"], message["content"]) for message in response.json()["messages"]] == [
        ("user", "legacy hello"),
        ("assistant", "legacy hi"),
    ]


def test_protocol_stream_projects_live_legacy_terminal_event() -> None:
    run_id = uuid.uuid4().hex
    thread_id = str(uuid.uuid4())
    event: BrokeredEvent = {
        "id": f"{run_id}-canceled",
        "event": event_names.MESSAGE_END,
        "data": {"usage": {}, "content": "", "status": "canceled"},
    }

    events = protocol_events_from_broker(
        event,
        run_id=run_id,
        thread_id=thread_id,
    )

    assert len(events) == 1
    assert events[0]["method"] == "lifecycle"
    assert events[0]["data"]["status"] == "canceled"
    assert events[0]["thread_id"] == thread_id


def _protocol_broker_event(
    *,
    run_id: str,
    method: str,
    seq: int,
    data: dict[str, Any],
) -> BrokeredEvent:
    event_id = f"{run_id}-{seq}"
    return {
        "id": event_id,
        "event": "message",
        "data": {
            "type": "event",
            "method": method,
            "params": {"namespace": [], "data": data},
            "seq": seq,
            "event_id": event_id,
        },
    }
