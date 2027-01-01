"""OpenRouter is told which requests belong to one chat, and nothing about that chat."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime import checkpointer
from app.agent_runtime.agent_stream_runner import execute_agent_invoke
from app.agent_runtime.runtime_config import AgentConfig
from app.config import settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.memory import AgentMemorySettings
from app.models.model import Model
from app.models.organization import Tenant
from tests.authz.lease_provider_wire import model_for
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.claude_chat import ChatWire, ClaudeChat, keep_chats_here
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_sent_requests import ALONE
from tests.test_openai_prompt_cache import Requests
from tests.test_openai_prompt_cache import requests as requests

OPENROUTER = "https://openrouter.ai/api/v1"


async def _ask(model: Any, words: str, chat: str) -> None:
    """Calls ``model`` the way a step of the chat's graph does."""

    async def step(asked: str) -> None:
        await model.ainvoke(asked)

    await RunnableLambda(step).ainvoke(words, {"configurable": {"thread_id": chat}})


every_client = pytest.mark.parametrize("leased", [False, True, "gateway"])


@every_client
async def test_each_chat_has_one_session_that_does_not_name_it(
    leased: bool | str, requests: Requests
) -> None:
    chats = [str(uuid4()) for _ in range(3)]

    async with model_for(leased, "openrouter", OPENROUTER) as model:

        async def ask(chat: str) -> None:
            for _ in range(2):
                await _ask(model, chat, chat)

        await asyncio.gather(*map(ask, chats))
        await model.ainvoke("대화가 아닌 호출")

    sessions = {(body["messages"][0]["content"], body.get("session_id")) for _, body in requests}
    assert len(requests) == 7 and ("대화가 아닌 호출", None) in sessions
    names = {name for _, name in sessions if name}
    assert len(sessions) == 4 and len(names) == 3
    assert all(len(name) == 64 and set(name) <= set("0123456789abcdef") for name in names)
    assert not any(chat.replace("-", "") in name for chat in chats for name in names)


@every_client
@pytest.mark.parametrize(
    ("provider", "base"),
    [
        ("openai", None),
        ("openai_compatible", "https://openrouter.ai.route.invalid/api/v1"),
        ("openai_compatible", "http://openrouter.ai/api/v1"),
        ("custom", "https://route.invalid/v1"),
    ],
)
async def test_no_other_connection_gets_it(
    leased: bool | str, provider: str, base: str | None, requests: Requests
) -> None:
    async with model_for(leased, provider, base) as model:
        await _ask(model, "질문", str(uuid4()))

    assert "session_id" not in requests[-1][1]


@pytest.mark.parametrize("prepared", [False, True])
async def test_every_question_of_a_real_chat_names_the_same_session(
    client: AsyncClient,
    requests: Requests,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
    concurrent_sqlite_sessions: None,
    prepared: bool,
) -> None:
    """The company has not switched on the setting for OpenAI's own cache."""
    saver = keep_chats_here(monkeypatch, tmp_path)
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    model = "anthropic/claude-sonnet-5.5"
    chats = []
    for _ in range(2):
        ident = await seed_conversation_with_agent(model_provider="openrouter", model_name=model)
        async with TestSession() as db:
            agent_id = (await db.get_one(Conversation, ident)).agent_id
            assert agent_id
            agent = await db.get_one(Agent, agent_id)
            (await db.get_one(Model, agent.model_id)).context_window = 1_000_000
            (await db.get_one(Tenant, TEST_TENANT_ID)).settings = {"kind": "personal"}
            if prepared:
                agent.runtime_policy = ALONE
                off: Any = {"memory_policy_override": "off"}
                db.add(AgentMemorySettings(agent_id=agent.id, **off))
            await db.commit()
        chats.append(ClaudeChat(client, ident, agent_id, saver, ChatWire()))

    sent = []
    for chat in chats:
        before = len(requests)
        runs = [await chat.ask("첫 질문"), await chat.ask("다음 질문")]
        assert [run.status for run in runs] == ["completed"] * 2
        assert {run.llm_path == "lease" for run in runs} == {prepared}
        sent.append({body.get("session_id") for _, body in requests[before:] if body.get("tools")})

    [first], [second] = sent
    assert first and second and first != second
    assert not any(chat.id.hex in name for chat in chats for name in (first, second))


async def test_a_scheduled_run_names_its_chat_as_well(
    requests: Requests,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    concurrent_sqlite_sessions: None,
) -> None:
    monkeypatch.setattr(checkpointer, "_checkpointer", InMemorySaver())
    keep_chats_here(monkeypatch, tmp_path)
    chat = await seed_conversation_with_agent(model_provider="openrouter")
    config = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openrouter",
        model_name="anthropic/claude-sonnet-5.5",
        api_key="unit-model-key",
        base_url=None,
        system_prompt="보고서를 돕습니다.",
        tools_config=[],
        thread_id=str(chat),
        user_id=str(TEST_USER_ID),
    )
    await execute_agent_invoke(config, [{"role": "user", "content": "주간 보고서를 써 줘"}])

    [(_, body)] = requests
    assert len(body["session_id"]) == 64
