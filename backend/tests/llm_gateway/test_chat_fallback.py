from __future__ import annotations

from dataclasses import replace
from typing import Any

import openai
import pytest
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.middleware_registry import build_middleware_instances
from app.agent_runtime.runtime.reliability import gateway_reliability
from app.agent_runtime.stream_retry_authority import StreamAttemptDenied
from app.llm_gateway.attempts import Limits
from app.llm_gateway.middleware import RouteFallbackMiddleware
from tests.llm_gateway.fakes import SPEC, Notes, Provider, model
from tests.llm_gateway.test_attempts import get_stock


@pytest.mark.parametrize(
    ("capability", "value"),
    [
        ("image_inputs", False),
        ("tool_calling", False),
        ("max_input_tokens", 1),
    ],
)
async def test_fallback_skips_incompatible_models(
    capability: str, value: bool | int, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Provider(401, "응답").install(monkeypatch)
    incompatible = model("google")
    incompatible.profile = {capability: value}
    last = model("anthropic")
    last.profile = {}
    middleware: list[Any] = [RouteFallbackMiddleware([incompatible, last])]
    agent = create_agent(
        model("openai"), tools=[get_stock], middleware=middleware, checkpointer=InMemorySaver()
    )
    question = HumanMessage(
        content=[
            {"type": "text", "text": "이 상품의 재고는?"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        ]
    )
    result = await agent.ainvoke(
        {"messages": [question]}, {"configurable": {"thread_id": "run"}}, durability="sync"
    )
    assert result["messages"][-1].text == "응답"
    assert wire.hosts == ["openai.example.test", "anthropic.example.test"]


async def test_an_owner_denial_does_not_send_to_another_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def deny(*_args: Any, **_kwargs: Any):
        raise StreamAttemptDenied()
        yield

    wire = Provider("보낼 수 없음").install(monkeypatch)
    denied = model("openai", permit_opener=deny)
    middleware: list[Any] = [RouteFallbackMiddleware([model("anthropic")])]
    agent = create_agent(denied, middleware=middleware, checkpointer=InMemorySaver())
    with pytest.raises(StreamAttemptDenied):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="실행")]},
            {"configurable": {"thread_id": "run"}},
            durability="sync",
        )
    assert wire.sent == []


@pytest.mark.parametrize("after_switch", [False, True])
async def test_a_busy_tool_selector_cannot_restart_on_another_chat_route(
    monkeypatch: pytest.MonkeyPatch, after_switch: bool
) -> None:
    first = ['{"tools":["get_stock"]}', 401] if after_switch else []
    wire = Provider(*first, 503).install(monkeypatch)
    selector_notes, chat_notes = Notes(), Notes()
    auxiliary = model("openai", selector_notes, spec=replace(SPEC, purpose="middleware"))
    [selector] = build_middleware_instances(
        [{"type": "llm_tool_selector", "params": {"model": auxiliary}}]
    )
    chat = [model(provider, chat_notes) for provider in ("anthropic", "google", "openai")]
    agent = create_agent(
        chat[0],
        tools=[get_stock],
        middleware=[*gateway_reliability(chat, Limits()), selector],
        checkpointer=InMemorySaver(),
    )
    with pytest.raises(openai.InternalServerError):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="재고를 확인해 주세요.")]},
            {"configurable": {"thread_id": "selector-failure"}},
            durability="sync",
        )

    prior = ["openai.example.test", "anthropic.example.test"] if after_switch else []
    assert wire.hosts == prior + ["openai.example.test"] * 3
    assert chat_notes.opened == ([("anthropic", 1, 1)] if after_switch else [])
    assert selector_notes.opened[-3:] == [("openai", n, n) for n in (1, 2, 3)]
