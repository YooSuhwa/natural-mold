"""Settings and global Assistant conversations use scoped AG-UI runs."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient

from app.agent_runtime.runtime_config import AssistantGraphConfig
from app.models.agent import Agent
from app.models.model import Model
from app.models.user import User
from app.services import assistant_conversation
from app.services.system_credential_resolver import ResolvedSystemModel
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_conversations_router import _run_frames, _send_chat
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_conversations_router import scripted_chat as scripted_chat

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _seed_agent() -> uuid.UUID:
    """Create User + Model + Agent. Return agent_id."""
    async with TestSession() as db:
        user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
        db.add(user)
        model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
        db.add(model)
        await db.flush()

        agent = Agent(
            user_id=user.id,
            name="Assistant Agent",
            system_prompt="You are helpful.",
            model_id=model.id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        db.add(agent)
        await db.commit()
        return agent.id


@pytest.mark.asyncio
async def test_settings_assistant_streams_through_its_bound_thread(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, scripted_chat: list[Any]
) -> None:
    agent_id = await _seed_agent()

    async def model(*_args: Any, **_kwargs: Any) -> ResolvedSystemModel:
        return ResolvedSystemModel("openai", "assistant-fixture", "test-api-key", None)

    monkeypatch.setattr(assistant_conversation, "resolve_system_model", model)
    binding = await client.put(f"/api/agents/{agent_id}/assistant/conversation/settings")
    assert binding.status_code == 200, binding.text
    cid = binding.json()["conversation_id"]
    frames = _run_frames(await _send_chat(client, cid, "시스템 프롬프트 수정해줘"))
    assert frames[0]["type"] == "RUN_STARTED" and frames[0]["threadId"] == cid
    assert frames[-1]["type"] == "RUN_FINISHED"
    assert (
        "".join(event["delta"] for event in frames if event["type"] == "TEXT_MESSAGE_CONTENT")
        == "Hello"
    )
    (cfg,) = scripted_chat
    assert isinstance(cfg, AssistantGraphConfig)
    assert cfg.target_agent_id == agent_id and cfg.thread_id == cid
    assert cfg.agent_id == binding.json()["runtime_agent_id"] and cfg.agent_id != str(agent_id)


@pytest.mark.asyncio
async def test_assistant_binding_hides_missing_agent(client: AsyncClient) -> None:
    response = await client.put(f"/api/agents/{uuid.uuid4()}/assistant/conversation/settings")
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "AGENT_NOT_FOUND"


@pytest.mark.asyncio
async def test_assistant_reopens_each_panel_with_its_own_conversation(client: AsyncClient) -> None:
    agent_id = await _seed_agent()
    panels = {}
    for panel in ("settings", "global"):
        url = f"/api/agents/{agent_id}/assistant/conversation/{panel}"
        first = await client.put(url)
        again = await client.put(url)
        assert first.status_code == again.status_code == 200, (first.text, again.text)
        assert first.json() == again.json()
        panels[panel] = first.json()
    assert panels["settings"]["runtime_agent_id"] == panels["global"]["runtime_agent_id"]
    assert panels["settings"]["conversation_id"] != panels["global"]["conversation_id"]
    for binding in panels.values():
        assert binding["initial_message"] is None
        assert (
            await client.get(f"/api/conversations/{binding['conversation_id']}")
        ).status_code == 404
