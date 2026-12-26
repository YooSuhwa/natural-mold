"""Catalog middleware that silently did not run, or ran outside the agent's credential.

* ``openai_moderation`` is opt-in and talks to OpenAI with the agent's own key, base URL
  and outbound client; it used to be added to every OpenAI agent and build ``OpenAI()``
  from the process environment.
* ``tool_call_limit`` passed ``limit``, which ``ToolCallLimitMiddleware`` rejects, so it
  never built.
* The tool selector override dropped ``apply_max_tools``, which LangChain passes on the
  ``on_parsing_failure`` fallback.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.middleware_registry import (
    _patched_llm_tool_selector_class,
    build_middleware_instances,
    get_provider_middleware,
)
from app.agent_runtime.model_client_cache import clear_model_cache
from app.agent_runtime.runtime.models import (
    MiddlewareModelCredentialRequiredError,
    OpenAIModerationModelRequiredError,
    _with_moderation_clients,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.outbound import client as outbound
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

MODERATION = [{"type": "openai_moderation", "params": {}}]


@pytest.fixture(autouse=True)
def _fresh_moderation_clients() -> Iterator[None]:
    """Moderation clients are kept per key and route; each test builds them on its own wire."""
    clear_model_cache()
    yield
    clear_model_cache()


def _cfg(**overrides: Any) -> AgentConfig:
    values: dict[str, Any] = {
        "org_context": unit_context(TEST_USER_ID),
        "provider": "openai",
        "model_name": "gpt-5.4-mini",
        "api_key": "sk-agent",
        "base_url": None,
        "system_prompt": "",
        "tools_config": [],
        "thread_id": "moderation-thread",
        "provider_api_keys": {"openai": "sk-agent"},
    }
    values.update(overrides)
    return AgentConfig(**values)


class _ToolFake(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> _ToolFake:
        return self


def _moderation_wire(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Route both moderation clients to an in-memory OpenAI that flags nothing."""
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = {"id": "m", "model": "omni-moderation-latest", "results": [{"flagged": False}]}
        return httpx.Response(200, json=body)

    wire = httpx.MockTransport(answer)
    monkeypatch.setattr(
        outbound, "outbound_http_client", lambda **_kw: httpx.AsyncClient(transport=wire)
    )
    monkeypatch.setattr(
        outbound, "outbound_sync_http_client", lambda **_kw: httpx.Client(transport=wire)
    )
    return seen


def test_no_provider_gets_moderation_added() -> None:
    assert get_provider_middleware("openai") == []


@pytest.mark.usefixtures("unconfigured_company")
def test_moderation_runs_on_the_agent_key_and_route_without_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://env-route.invalid/v1")
    seen = _moderation_wire(monkeypatch)
    cfg = _cfg(base_url="https://gateway.example/v1")

    middleware = build_middleware_instances(_with_moderation_clients(MODERATION, cfg))
    agent = create_agent(
        model=_ToolFake(messages=iter([AIMessage(content="fine")])),
        tools=[],
        middleware=middleware,
    )
    out = asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "hello"}]}))

    assert out["messages"][-1].content == "fine"
    sync_agent = create_agent(
        model=_ToolFake(messages=iter([AIMessage(content="fine")])),
        tools=[],
        middleware=middleware,
    )
    assert sync_agent.invoke({"messages": [{"role": "user", "content": "hi"}]})["messages"]
    assert len(seen) == 4
    for request in seen:
        assert str(request.url) == "https://gateway.example/v1/moderations"
        assert request.headers["authorization"] == "Bearer sk-agent"


def test_moderation_without_a_base_url_pins_the_openai_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://env-route.invalid/v1")
    _moderation_wire(monkeypatch)

    [config] = _with_moderation_clients(MODERATION, _cfg())

    for client in (config["params"]["client"], config["params"]["async_client"]):
        assert str(client.base_url) == "https://api.openai.com/v1/"
        assert client.api_key == "sk-agent"


def test_a_non_openai_agent_is_told_moderation_needs_an_openai_model() -> None:
    cfg = _cfg(provider="anthropic", api_key="sk-ant", provider_api_keys={"anthropic": "x"})
    with pytest.raises(OpenAIModerationModelRequiredError) as raised:
        _with_moderation_clients(MODERATION, cfg)
    assert raised.value.code == "openai_moderation_requires_openai_model"


def test_an_openai_agent_without_a_key_is_told_before_it_runs() -> None:
    with pytest.raises(MiddlewareModelCredentialRequiredError) as raised:
        _with_moderation_clients(MODERATION, _cfg(api_key=None, provider_api_keys=None))
    assert raised.value.code == "middleware_model_credential_required"


def test_other_middleware_needs_no_openai_key() -> None:
    configs = [{"type": "tool_retry", "params": {}}]
    assert _with_moderation_clients(configs, _cfg(provider_api_keys=None)) is configs


@pytest.mark.asyncio
async def test_preparation_hands_moderation_its_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runtime path resolves the clients before the middleware is built."""
    _moderation_wire(monkeypatch)
    captured: list[list[dict[str, Any]]] = []

    class _Stop(Exception):
        pass

    def capture(configs: list[dict[str, Any]]) -> list[Any]:
        captured.append(configs)
        raise _Stop

    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [object()])
    monkeypatch.setattr(builder, "build_skill_dependency_tool_configs", lambda **_kw: [])

    async def memory_off(_cfg: AgentConfig, *, is_trigger_mode: bool) -> str:
        return "off"

    monkeypatch.setattr(builder, "_memory_write_policy_for_run", memory_off)
    monkeypatch.setattr(builder, "build_middleware_instances", capture)

    with pytest.raises(_Stop):
        await builder._prepare_runtime_components(
            _cfg(middleware_configs=MODERATION),
            is_trigger_mode=False,
            include_ask_user=False,
            include_agent_memory_file=False,
        )
    [[config]] = captured
    assert config["params"]["async_client"].api_key == "sk-agent"


def test_tool_call_limit_builds_from_the_catalog_default() -> None:
    [limit] = build_middleware_instances([{"type": "tool_call_limit", "params": {}}])
    assert (limit.run_limit, limit.thread_limit, limit.exit_behavior) == (20, None, "continue")


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"thread_limit": 10}, (None, 10)),
        ({"thread_limit": 50, "run_limit": 5}, (5, 50)),
    ],
)
def test_a_thread_limit_is_kept_as_configured(
    params: dict[str, int], expected: tuple[int | None, int]
) -> None:
    [limit] = build_middleware_instances([{"type": "tool_call_limit", "params": params}])
    assert (limit.run_limit, limit.thread_limit) == expected


def test_a_stored_limit_is_a_run_limit_that_stops_the_extra_call() -> None:
    executed: list[int] = []

    @tool
    def ping(n: int) -> str:
        """Count a call."""
        executed.append(n)
        return "pong"

    calls = [
        AIMessage(content="", tool_calls=[{"name": "ping", "args": {"n": i}, "id": f"c{i}"}])
        for i in range(3)
    ]
    middleware = build_middleware_instances([{"type": "tool_call_limit", "params": {"limit": 2}}])
    agent = create_agent(
        model=_ToolFake(messages=iter([*calls, AIMessage(content="done")])),
        tools=[ping],
        middleware=middleware,
    )
    out = agent.invoke({"messages": [{"role": "user", "content": "go"}]})

    assert executed == [0, 1]
    blocked = [m for m in out["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "c2"]
    assert blocked and "limit" in str(blocked[0].content).lower()


def _selection_request(names: list[str]) -> Any:
    tools = [SimpleNamespace(name=name) for name in names]
    return SimpleNamespace(tools=tools, override=lambda **kw: SimpleNamespace(**kw))


def test_the_tool_selector_fallback_keeps_every_tool() -> None:
    selector_cls = _patched_llm_tool_selector_class()
    assert selector_cls is not None
    selector = selector_cls(max_tools=1, on_parsing_failure="all")
    request = _selection_request(["a", "b"])

    selected = selector._process_selection_response(
        {"tools": ["a", "b"]}, request.tools, ["a", "b"], request, apply_max_tools=False
    )
    assert [t.name for t in selected.tools] == ["a", "b"]


def test_the_tool_selector_reads_plain_names_and_caps_them() -> None:
    selector_cls = _patched_llm_tool_selector_class()
    assert selector_cls is not None
    selector = selector_cls(max_tools=1)
    request = _selection_request(["a", "b"])

    selected = selector._process_selection_response(
        {"tools": ["b", "a"]}, request.tools, ["a", "b"], request
    )
    assert [t.name for t in selected.tools] == ["b"]


def test_the_tool_selector_still_reads_const_objects() -> None:
    selector_cls = _patched_llm_tool_selector_class()
    assert selector_cls is not None
    selector = selector_cls()
    request = _selection_request(["a", "b"])

    selected = selector._process_selection_response(
        json.loads('{"tools": [{"const": "b"}]}'), request.tools, ["a", "b"], request
    )
    assert [t.name for t in selected.tools] == ["b"]
