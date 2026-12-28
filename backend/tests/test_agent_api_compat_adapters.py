from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import select

from app.agent_api.runtime_service import validate_messages
from app.agent_runtime.message_utils import convert_to_langchain_messages
from app.exceptions import ValidationError
from app.models.conversation_run import ConversationRun
from app.schemas.agent_api import AgentRunInput, AgentRunRequest
from app.schemas.conversation_refs import JsonValue
from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("legacy_run_executor")]


async def test_api_message_boundary_preserves_multimodal_tool_use_extensions() -> None:
    message = {
        "role": "user",
        "content": [
            {
                "type": "text",
                "text": "Find the deployment",
                "cache_control": {"type": "ephemeral"},
            },
            {
                "type": "tool_use",
                "id": "call-1",
                "name": "lookup_deployment",
                "input": {"query": "agent", "options": {"locale": "ko", "limit": 3}},
                "provider_extension": {"trace": {"sampled": True}},
            },
        ],
        "provider_options": {"priority": "high", "nested": {"attempt": 1}},
    }
    request = AgentRunRequest(agent_id="agent-1", input=AgentRunInput(messages=[message]))

    messages = validate_messages(request)
    converted = convert_to_langchain_messages(messages)

    assert messages == [message]
    assert converted[0].content == message["content"]


@pytest.mark.parametrize(
    "message",
    [
        {"role": 7, "content": "invalid role"},
        {"role": "user", "content": [42]},
    ],
    ids=["non-string-role", "non-block-content"],
)
async def test_api_message_boundary_rejects_malformed_role_or_content(
    message: dict[str, JsonValue],
) -> None:
    request = AgentRunRequest(agent_id="agent-1", input=AgentRunInput(messages=[message]))

    with pytest.raises(ValidationError) as error:
        validate_messages(request)

    assert error.value.code == "AGENT_API_MESSAGE_INVALID"


async def test_dify_chat_messages_blocking_adapter(client, db, monkeypatch):
    agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)
    agent.runtime_policy = {"version": 1, "todo": {"enabled": False}}
    await db.commit()

    async def fake_invoke(cfg, messages_history, **_kwargs):
        assert messages_history[-1]["content"] == "요약해줘"
        assert cfg.runtime_policy.source == "stored"
        assert cfg.runtime_policy.effective.todo.enabled is False
        return "Dify style answer"

    monkeypatch.setattr(
        "app.agent_api.runtime_service.execute_agent_invoke",
        fake_invoke,
    )

    response = await client.post(
        f"/v1/agents/{deployment.public_id}/chat-messages",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"query": "요약해줘", "response_mode": "blocking", "user": "abc-123"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Dify style answer"
    assert body["conversation_id"].startswith("thr_")
    assert body["message_id"].startswith("run_")


async def test_dify_existing_thread_rejects_noncanonical_runtime_policy_snapshot(
    client, db, monkeypatch
):
    from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY
    from app.models.conversation import Conversation

    _agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)
    thread_response = await client.post(
        "/v1/threads",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": deployment.public_id, "user": "external-user-1"},
    )
    assert thread_response.status_code == 201
    thread = thread_response.json()

    conversation = await db.get(Conversation, uuid.UUID(thread["conversation_id"]))
    assert conversation is not None
    conversation.runtime_policy_snapshot = {"version": 1}
    conversation.runtime_policy_version = 1
    conversation.runtime_policy_hash = LEGACY_RUNTIME_POLICY.policy_hash
    conversation.runtime_policy_source = "legacy_compat"
    await db.commit()

    async def fail_invoke(*_args, **_kwargs):
        raise AssertionError("invalid policy must reject before invocation")

    monkeypatch.setattr("app.agent_api.runtime_service.execute_agent_invoke", fail_invoke)
    response = await client.post(
        f"/v1/agents/{deployment.public_id}/chat-messages",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={
            "query": "Continue",
            "response_mode": "blocking",
            "conversation_id": thread["id"],
            "user": "external-user-1",
        },
    )

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "RUNTIME_POLICY_SNAPSHOT_INVALID",
            "message": "RUNTIME_POLICY_SNAPSHOT_INVALID",
        }
    }


async def test_dify_workflow_run_blocking_adapter(client, db, monkeypatch):
    _agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)

    async def fake_invoke(_cfg, messages_history, **_kwargs):
        assert messages_history[-1]["content"] == "Run workflow"
        return "Workflow answer"

    monkeypatch.setattr(
        "app.agent_api.runtime_service.execute_agent_invoke",
        fake_invoke,
    )

    response = await client.post(
        "/v1/workflows/run",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={
            "inputs": {"agent_id": deployment.public_id, "query": "Run workflow"},
            "response_mode": "blocking",
            "user": "abc-123",
        },
    )

    assert response.status_code == 200
    assert response.json()["data"]["outputs"]["answer"] == "Workflow answer"


async def test_openai_chat_completions_blocking_adapter(client, db, monkeypatch):
    _agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)

    async def fake_invoke(_cfg, messages_history, **_kwargs):
        assert messages_history[-1]["content"] == "Hello"
        return "OpenAI compatible answer"

    monkeypatch.setattr(
        "app.agent_api.runtime_service.execute_agent_invoke",
        fake_invoke,
    )

    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={
            "model": deployment.public_id,
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": False,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == deployment.public_id
    assert body["choices"][0]["message"]["content"] == "OpenAI compatible answer"


async def test_openai_chat_completions_streaming_adapter_emits_openai_chunks(
    client, db, monkeypatch
):
    _agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)

    async def fake_stream(_cfg, messages_history, **_kwargs):
        assert messages_history[-1]["content"] == "Hello"
        yield 'event: content_delta\ndata: {"content":"Hel"}\n\n'
        yield 'event: content_delta\ndata: {"content":"lo"}\n\n'

    monkeypatch.setattr(
        "app.agent_api.runtime_service.execute_agent_stream",
        fake_stream,
    )

    async with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={
            "model": deployment.public_id,
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": True,
        },
    ) as response:
        body = (await response.aread()).decode()

    assert response.status_code == 200
    assert "event: run_start" not in body
    assert "chat.completion.chunk" in body
    assert '"delta":{"role":"assistant"}' in body
    assert '"delta":{"content":"Hel"}' in body
    assert '"delta":{"content":"lo"}' in body
    assert '"finish_reason":"stop"' in body
    assert "data: [DONE]" in body


@pytest.mark.parametrize("path", ["/v1/runs/stream", "/v1/chat/completions"])
@pytest.mark.parametrize(
    ("asked", "ended"), [("create_ticket", "failed"), ("ask_user", "completed")]
)
async def test_a_stream_left_at_an_approval_ends_as_a_failed_run(
    client, db, monkeypatch, path: str, asked: str, ended: str
) -> None:
    """Whoever reads the stream can answer the agent's question later, but approve nothing."""
    _agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)
    card = {"interrupt_id": "i1", "action_requests": [{"name": asked, "args": {}}]}

    async def fake_stream(_cfg, _messages, **_kwargs):
        yield 'event: content_delta\ndata: {"content":"Let me check."}\n\n'
        yield f"event: interrupt\ndata: {json.dumps(card)}\n\n"

    monkeypatch.setattr("app.agent_api.runtime_service.execute_agent_stream", fake_stream)
    messages = [{"role": "user", "content": "Hello"}]
    body: dict[str, Any] = (
        {"agent_id": deployment.public_id, "input": {"messages": messages}}
        if path == "/v1/runs/stream"
        else {"model": deployment.public_id, "messages": messages, "stream": True}
    )
    headers = {"Authorization": f"Bearer {cleartext}"}
    async with client.stream("POST", path, headers=headers, json=body) as response:
        text = (await response.aread()).decode()

    assert "Let me check." in text
    assert ("승인이 필요한 도구에서" in text) is (ended == "failed")
    run = (await db.scalars(select(ConversationRun))).one()
    await db.refresh(run)
    assert run.status == ended
