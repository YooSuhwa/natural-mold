"""Direct chat retries through the real OpenAI SSE parser and LangGraph v3 stream."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import httpx
import httpx2
import openai
import pytest
from ag_ui.core import TextMessageContentEvent
from langchain.agents import create_agent
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import NodeCancelledError

from app.agent_runtime import model_provider_builders
from app.agent_runtime.ag_ui_v1_text import PublicTextMessages, message_id
from app.agent_runtime.lease_bound_model import LeaseBoundChatModelMixin
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.runtime_component_builder import _build_model_candidates, _prepare_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.stream_retry_authority import StreamAttemptDenied
from app.agent_runtime.stream_retry_policy import PartialModelStreamError, delegation_retry_stopped
from app.config import settings
from app.guardrails.stream import BURST, LOOKBACK
from app.llm_gateway.middleware import RouteFallbackMiddleware
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

pytestmark = pytest.mark.filterwarnings(
    "ignore:The v3 streaming protocol on Pregel is experimental"
)

CONCURRENCY = "Concurrency limit exceeded for user, please retry later"
TIMEOUT = "bad response status code 504"
VISIBLE = "partial".ljust(BURST, "·")
CHILD_ANSWER = "partial child result"
HELD_TAIL = "가" * LOOKBACK


def _chunk(**delta: Any) -> dict[str, Any]:
    return {
        "object": "chat.completion.chunk",
        "id": "completion-1",
        "created": 0,
        "model": "gpt-4o-mini",
        "choices": [{"delta": delta, "index": 0, "finish_reason": None}],
    }


def _error(message: str) -> dict[str, Any]:
    return {"error": {"type": "openai_error", "message": message}}


def _stream(*frames: dict[str, Any]) -> httpx.Response:
    data = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=data + "data: [DONE]\n\n",
    )


@dataclass
class Gateway:
    respond: Callable[[], httpx.Response]
    models: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    authorization: list[str] = field(default_factory=list)
    message_roles: tuple[str, ...] = ()

    def handle(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert request.method == "POST" and request.url.path == "/v1/chat/completions"
        assert payload["stream"] is True
        self.hosts.append(request.url.host)
        self.authorization.append(request.headers.get("Authorization", ""))
        self.models.append(payload["model"])
        self.message_roles = tuple(message["role"] for message in payload["messages"])
        return self.respond()


@pytest.fixture(autouse=True)
async def _models_for_this_run(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    from dataclasses import replace

    from app.agent_runtime.runtime import gateway_chat
    from app.llm_gateway.lifetime import model_lifetime
    from tests.llm_gateway.fakes import no_wait

    base = gateway_chat.chat_guard
    monkeypatch.setattr(
        gateway_chat, "chat_guard", lambda *a, **kw: replace(base(*a, **kw), sleep=no_wait)
    )
    async with model_lifetime():
        yield


@pytest.fixture
async def gateway(
    monkeypatch: pytest.MonkeyPatch, unconfigured_company: None
) -> AsyncIterator[Gateway]:
    def reject_network(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("provider test attempted to connect outside its mock wire")

    for library in (httpx, httpx2):
        monkeypatch.setattr(library.AsyncHTTPTransport, "handle_async_request", reject_network)
        monkeypatch.setattr(library.HTTPTransport, "handle_request", reject_network)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    wire = Gateway(lambda: _stream(_chunk(content="finished")))
    from tests.authz.lease_provider_wire import install_wire

    install_wire(monkeypatch).handler = lambda request, lib: wire.handle(request)
    transport = httpx.MockTransport(wire.handle)
    with httpx.Client(transport=transport) as client:
        async with httpx.AsyncClient(transport=transport) as async_client:
            monkeypatch.setattr(model_provider_builders, "_MODEL_CACHE", OrderedDict())
            monkeypatch.setattr(
                model_provider_builders, "outbound_http_client", lambda **kw: async_client
            )
            monkeypatch.setattr(
                model_provider_builders, "outbound_sync_http_client", lambda **kw: client
            )
            monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", InMemorySaver)
            monkeypatch.setattr(settings, "chat_stream_retry_providers", {"openai_compatible"})
            monkeypatch.setattr(
                settings,
                "chat_stream_retry_origins",
                {
                    "openai_compatible": [
                        "https://gateway.test",
                        "https://fallback.test",
                        "https://child.test",
                    ]
                },
            )
            yield wire


def authorized_routes(
    models: Sequence[Any], authorize: Callable[[], Awaitable[None]]
) -> RouteFallbackMiddleware:
    from tests.llm_gateway.fakes import no_wait

    @asynccontextmanager
    async def approved(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        await authorize()
        yield

    for model in models:
        model._lease_guard = replace(model._lease_guard, permit_opener=approved, sleep=no_wait)
    return RouteFallbackMiddleware(fallbacks=list(models[1:]))


def _config(*, explicit_retries: int | None = None) -> AgentConfig:
    configs = (
        [{"type": "model_retry", "params": {"max_retries": explicit_retries}}]
        if explicit_retries is not None
        else []
    )
    return AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai_compatible",
        model_name="gpt-4o-mini",
        api_key="test-key",
        base_url="https://gateway.test/v1",
        system_prompt="Answer briefly.",
        tools_config=[],
        thread_id="retry-chat",
        middleware_configs=configs,
        model_fallback_chain=[
            {
                "provider": "openai_compatible",
                "model_name": "gpt-4o",
                "base_url": "https://fallback.test/v1",
                "api_key": "test-fallback-only",
            }
        ],
    )


async def _messages(
    graph: Any,
    messages: list[Any],
    config: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    stream = await graph.astream_events({"messages": messages}, config=config, version="v3")
    async for event in stream:
        if event["method"] == "messages":
            frame, _ = event["params"]["data"]
            yield frame


def _text(frames: list[dict[str, Any]]) -> list[str]:
    """Use the chat projection for both live deltas and checked block snapshots."""
    messages = PublicTextMessages("stream-retry", ())
    chunks = []
    for index, frame in enumerate(frames):
        message = messages.select(
            None, message_id(frame), str(index), starts=frame.get("event") == "message-start"
        )
        for event in messages.project(frame, None, message):
            if isinstance(event, TextMessageContentEvent):
                chunks.append(event.delta)
    return chunks


@pytest.mark.parametrize("message", [CONCURRENCY, TIMEOUT])
async def test_early_sse_error_recovers_once_in_100_graph_runs(
    gateway: Gateway, message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.llm_gateway import health

    clock = Mock()
    monkeypatch.setattr(health, "datetime", clock)
    models = _build_model_candidates(_config())
    retry = RouteFallbackMiddleware(fallbacks=models[1:])
    graph = create_agent(model=models[0], middleware=[retry])
    gateway.respond = lambda: (
        _stream(_error(message)) if len(gateway.models) % 2 else _stream(_chunk(content="finished"))
    )
    for index in range(100):
        clock.now.return_value = datetime(2026, 1, 1, tzinfo=UTC) + index * health.WINDOW
        frames = [frame async for frame in _messages(graph, [{"role": "user", "content": "Hi"}])]
        assert _text(frames) == ["finished"]
        assert sum(frame["event"] == "message-finish" for frame in frames) == 1
    assert gateway.hosts == ["gateway.test"] * 200


@pytest.mark.parametrize("message", [CONCURRENCY, TIMEOUT])
async def test_a_fifth_early_error_in_one_health_window_stops_the_retry(
    gateway: Gateway,
    message: str,
) -> None:
    from app.llm_gateway.health import RouteHealth

    model = _build_model_candidates(_config())[0]
    graph = create_agent(model=model, middleware=[RouteFallbackMiddleware([])])
    gateway.respond = lambda: (
        _stream(_error(message)) if len(gateway.models) % 2 else _stream(_chunk(content="finished"))
    )

    async def complete() -> list[str]:
        frames = [frame async for frame in _messages(graph, [{"role": "user", "content": "Hi"}])]
        return _text(frames)

    for _ in range(4):
        assert await complete() == ["finished"]
    with pytest.raises(openai.APIError):
        await complete()
    assert gateway.hosts == ["gateway.test"] * 9
    assert isinstance(model, LeaseBoundChatModelMixin)
    guard = model._lease_guard
    from app.llm_gateway.guard import GatewayGuard

    assert isinstance(guard, GatewayGuard)
    [status] = await RouteHealth().statuses([guard.route])
    assert status.live_state == "open"


@pytest.mark.parametrize(
    ("mode", "expected_error"),
    [
        ("text", openai.APIError),
        ("held", openai.APIError),
        ("role", openai.APIError),
        ("tool", openai.APIError),
        ("tool_disconnect", (httpx.ReadError, openai.APIConnectionError)),
        ("unknown", openai.APIError),
        ("401", openai.AuthenticationError),
        ("403", openai.PermissionDeniedError),
    ],
)
async def test_direct_chat_wiring_never_replays_partial_or_denied(
    gateway: Gateway, mode: str, expected_error: type[Exception] | tuple[type[Exception], ...]
) -> None:
    def response() -> httpx.Response:
        if mode in {"401", "403"}:
            return httpx.Response(int(mode), json={"error": {"message": TIMEOUT}})
        if mode == "unknown":
            return _stream(_error("Unsupported response format"))
        if mode == "role":
            return _stream(_chunk(role="assistant"), _error(TIMEOUT))
        if mode == "text":
            return _stream(_chunk(content=VISIBLE + HELD_TAIL), _error(TIMEOUT))
        if mode == "held":
            return _stream(_chunk(content="partial"), _error(TIMEOUT))
        fragment = {
            "index": 0,
            "id": "tool-1",
            "type": "function",
            "function": {"name": "current_datetime", "arguments": "{"},
        }
        chunk = _chunk(tool_calls=[fragment])
        if mode == "tool_disconnect":

            class InterruptedStream(httpx.AsyncByteStream):
                async def __aiter__(self) -> AsyncIterator[bytes]:
                    yield f"data: {json.dumps(chunk)}\n\n".encode()
                    raise httpx.ReadError("test connection closed")

            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=InterruptedStream()
            )
        return _stream(chunk, _error(CONCURRENCY))

    gateway.respond = response
    graph, history, config = await _prepare_agent(
        _config(explicit_retries=2), messages_history=[{"role": "user", "content": "Hi"}]
    )
    frames: list[dict[str, Any]] = []

    async def consume() -> None:
        async for frame in _messages(graph, history, config):
            frames.append(frame)

    partial = mode in {"text", "held", "tool", "tool_disconnect"}
    with pytest.raises(PartialModelStreamError if partial else expected_error) as caught:
        await consume()
    if partial:
        assert isinstance(caught.value.__cause__, expected_error)
    if mode == "role":
        assert gateway.models == ["gpt-4o-mini"] * 2 + ["gpt-4o"] * 2
    elif mode in {"401", "403"}:
        assert gateway.models == ["gpt-4o-mini", "gpt-4o"]
    else:
        assert gateway.models == ["gpt-4o-mini"]
    if mode == "text":
        assert _text(frames) == [VISIBLE]
    elif mode == "held":
        assert _text(frames) == []
    elif mode.startswith("tool"):
        tool_starts = [
            frame["content"]
            for frame in frames
            if frame["event"] == "content-block-start"
            and frame["content"]["type"] == "tool_call_chunk"
        ]
        assert [tool["id"] for tool in tool_starts] == ["tool-1"]


@pytest.mark.parametrize("cut", ["error", "disconnect", "garbled"])
@pytest.mark.parametrize("shown", ["text", "held", "tool", "nothing", "opening"])
async def test_a_provider_without_direct_retries_never_repeats_output_the_user_saw(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, shown: str, cut: str
) -> None:
    """Models outside ``chat_stream_retry_providers`` use the general retry and fallback."""
    monkeypatch.setattr(settings, "chat_stream_retry_providers", frozenset())
    monkeypatch.setattr(
        "langchain.agents.middleware.model_retry.calculate_delay", lambda *_a, **_kw: 0
    )
    fragment = {
        "index": 0,
        "id": "tool-1",
        "type": "function",
        "function": {"name": "current_datetime", "arguments": "{"},
    }
    first = {
        "text": [_chunk(content=VISIBLE + HELD_TAIL)],
        "held": [_chunk(content="partial")],
        "tool": [_chunk(tool_calls=[fragment])],
        "opening": [_chunk(role="assistant", content="")],
        "nothing": [],
    }[shown]

    class Disconnected(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for frame in first:
                yield f"data: {json.dumps(frame)}\n\n".encode()
            if cut == "garbled":
                yield b"data: <html>bad gateway</html>\n\n"
                return
            raise httpx.ReadError("test connection closed")

    def response() -> httpx.Response:
        if len(gateway.models) > 1:
            return _stream(_chunk(content="finished"))
        if cut == "error":
            return _stream(*first, _error(TIMEOUT))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Disconnected()
        )

    gateway.respond = response
    graph, history, config = await _prepare_agent(
        _config(explicit_retries=2), messages_history=[{"role": "user", "content": "Hi"}]
    )
    frames: list[dict[str, Any]] = []

    async def consume() -> None:
        async for frame in _messages(graph, history, config):
            frames.append(frame)

    if shown in {"nothing", "opening"}:
        if cut in {"error", "garbled"}:
            with pytest.raises(openai.APIError if cut == "error" else json.JSONDecodeError):
                await consume()
            assert gateway.models == ["gpt-4o-mini"]
            return
        await consume()
        assert _text(frames) == ["finished"]
        assert len(gateway.models) == 2
        return
    with pytest.raises(PartialModelStreamError) as caught:
        await consume()
    assert delegation_retry_stopped(caught.value)
    assert gateway.models == ["gpt-4o-mini"]
    assert _text(frames) == ([VISIBLE] if shown == "text" else [])


async def test_stop_before_retry_does_not_send_again(gateway: Gateway) -> None:

    first_send = asyncio.Event()

    def response() -> httpx.Response:
        first_send.set()
        return _stream(_error(TIMEOUT))

    gateway.respond = response
    models = _build_model_candidates(_config())

    async def hold(_seconds: float) -> None:
        await asyncio.Event().wait()

    for model in models:
        assert isinstance(model, LeaseBoundChatModelMixin)
        model._lease_guard = replace(model._lease_guard, sleep=hold)
    graph = create_agent(
        model=models[0],
        middleware=[RouteFallbackMiddleware(fallbacks=models[1:])],
    )

    async def consume() -> None:
        async for _ in _messages(graph, [{"role": "user", "content": "Hi"}]):
            pass

    task = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(first_send.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=10)
        assert gateway.models == ["gpt-4o-mini"]
    finally:
        task.cancel()


async def test_gateway_exhaustion_honors_configured_total_across_fallback(gateway: Gateway) -> None:
    gateway.respond = lambda: httpx.Response(
        429, json={"error": {"type": "rate_limit_exceeded", "message": "Too many requests"}}
    )
    graph, history, config = await _prepare_agent(
        _config(explicit_retries=1), messages_history=[{"role": "user", "content": "Hi"}]
    )

    async def consume() -> None:
        async for _ in _messages(graph, history, config):
            pass

    with pytest.raises(openai.RateLimitError):
        await consume()
    assert gateway.models == ["gpt-4o-mini"] * 2 + ["gpt-4o"] * 2


async def test_retry_after_completed_tool_reuses_result_once(gateway: Gateway) -> None:
    from langchain_core.tools import tool

    calls: list[int] = []

    @tool
    def count_items(value: int) -> str:
        """Count a generated batch."""
        calls.append(value)
        return str(value)

    tool_call = {
        "id": "call-1",
        "index": 0,
        "type": "function",
        "function": {"name": "count_items", "arguments": '{"value": 3}'},
    }
    model_calls = iter(
        [
            _stream(_chunk(tool_calls=[tool_call])),
            _stream(_error(TIMEOUT)),
            _stream(_chunk(content="done")),
        ]
    )
    gateway.respond = lambda: next(model_calls)
    models = _build_model_candidates(_config())
    graph = create_agent(
        model=models[0],
        tools=[count_items],
        middleware=[RouteFallbackMiddleware(fallbacks=models[1:])],
    )
    frames = [frame async for frame in _messages(graph, [{"role": "user", "content": "Count"}])]
    assert _text(frames) == ["done"]
    assert calls == [3]
    assert len(gateway.models) == 3


@pytest.mark.parametrize("mode", ["enabled", "zero_retries", "disabled"])
async def test_gateway_opt_in_and_explicit_retry_limit_in_production_chat(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "disabled":
        monkeypatch.setattr(settings, "chat_stream_retry_providers", frozenset())
    cfg = _config(explicit_retries=0 if mode == "zero_retries" else None)
    cfg.model_fallback_chain = None
    gateway.respond = lambda: (
        _stream(_error(TIMEOUT))
        if len(gateway.models) == 1
        else _stream(_chunk(content="finished"))
    )
    graph, history, config = await _prepare_agent(
        cfg, messages_history=[{"role": "user", "content": "Hi"}]
    )

    async def collect() -> list[dict[str, Any]]:
        return [frame async for frame in _messages(graph, history, config)]

    if mode == "enabled":
        assert _text(await collect()) == ["finished"]
        assert len(gateway.models) == 2
    else:
        with pytest.raises(openai.APIError):
            await collect()
        assert len(gateway.models) == 1


@pytest.mark.parametrize("explicit", [False, True], ids=["implicit", "explicit"])
async def test_general_purpose_retries_only_its_own_models(
    gateway: Gateway, explicit: bool
) -> None:

    cfg = _config(explicit_retries=1)
    expected = ["gpt-4o-mini"] * 4
    if explicit:
        child = _config()
        child.model_name = "explicit-child"
        child.model_fallback_chain = [
            {
                "provider": "openai_compatible",
                "model_name": "explicit-fallback",
                "base_url": "https://child.test/v1",
                "api_key": "test-child-only",
            }
        ]
        models = _build_model_candidates(child)
        cfg.subagents_config = [
            {
                "name": "general-purpose",
                "description": "Delegate",
                "system_prompt": "Summarize",
                "model": models[0],
                "middleware": [RouteFallbackMiddleware(fallbacks=models[1:])],
            }
        ]
        expected = ["gpt-4o-mini", "explicit-child", "explicit-child", "gpt-4o-mini"]
    call = {
        "index": 0,
        "id": "task-1",
        "type": "function",
        "function": {
            "name": "task",
            "arguments": json.dumps(
                {"subagent_type": "general-purpose", "description": "Summarize"}
            ),
        },
    }
    responses = iter(
        [
            _stream(_chunk(tool_calls=[call])),
            _stream(_error(TIMEOUT)),
            _stream(_chunk(content="Child completed")),
            _stream(_chunk(content="Parent completed")),
        ]
    )
    gateway.respond = lambda: next(responses)
    graph, history, config = await _prepare_agent(
        cfg,
        messages_history=[{"role": "user", "content": "Delegate"}],
    )
    frames = [frame async for frame in _messages(graph, history, config)]
    assert "".join(_text(frames)) == "Child completedParent completed"
    assert gateway.models == expected


@pytest.mark.parametrize(("opted_in", "in_child"), [(False, True), (True, True), (True, False)])
async def test_a_tool_call_cut_at_the_output_limit_never_runs(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, opted_in: bool, in_child: bool
) -> None:
    """Only a provider without its own stream retry is asked again after output began."""
    if not opted_in:
        monkeypatch.setattr(settings, "chat_stream_retry_providers", frozenset())
    cfg = _config()
    cfg.model_fallback_chain = None
    roles: list[tuple[str, ...]] = []

    def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        function = {"name": name, "arguments": json.dumps(args)}
        return {"index": 0, "id": f"call-{name}", "type": "function", "function": function}

    def respond() -> httpx.Response:
        roles.append(gateway.message_roles)
        if in_child and len(roles) == 1:
            task = {"subagent_type": "general-purpose", "description": "Count"}
            return _stream(_chunk(tool_calls=[call("task", task)]))
        if "tool" in gateway.message_roles[-1:]:
            return _stream(_chunk(content="Counted"))
        cut = _chunk()
        cut["choices"][0]["finish_reason"] = "length"
        return _stream(_chunk(tool_calls=[call("calculator", {"expression": "1+1"})]), cut)

    gateway.respond = respond
    graph, history, config = await _prepare_agent(
        cfg, messages_history=[{"role": "user", "content": "Count"}]
    )
    if in_child:
        frames = [frame async for frame in _messages(graph, history, config)]
        assert _text(frames)[-1] == "Counted"
        assert ["tool" in seen for seen in roles] == [False] * (len(roles) - 1) + [True]
        return
    with pytest.raises(OutputLimitError):
        async for _ in _messages(graph, history, config):
            pass
    assert all("tool" not in seen for seen in roles)
    assert len(roles) == int(in_child) + 1


@pytest.mark.parametrize("parent_provider", ["openai_compatible", "openrouter"])
@pytest.mark.parametrize("failure", ["partial", "held", "unknown", "exhausted"])
async def test_parent_tool_retry_cannot_replay_child_side_effect_after_terminal_model_failure(
    gateway: Gateway, parent_provider: str, failure: str
) -> None:
    from langchain_core.tools import tool

    effects: list[int] = []

    @tool
    def record_item(number: int) -> str:
        """Record one test item."""
        effects.append(number)
        return "recorded"

    def tool_frame(name: str, args: dict[str, Any]) -> httpx.Response:
        call = {
            "index": 0,
            "id": f"call-{name}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        return _stream(_chunk(tool_calls=[call]))

    def respond() -> httpx.Response:
        model = gateway.models[-1]
        number = gateway.models.count(model)
        if model == "child-effect":
            if "tool" not in gateway.message_roles:
                return tool_frame("record_item", {"number": 7})
            if failure == "partial":
                return _stream(_chunk(content=f"{CHILD_ANSWER} and"), _error(TIMEOUT))
            if failure == "held":
                return _stream(_chunk(content="partial"), _error(TIMEOUT))
            return _stream(_error("Unsupported format" if failure == "unknown" else TIMEOUT))
        if number == 1:
            return tool_frame("task", {"subagent_type": "recorder", "description": "Record"})
        return _stream(_chunk(content="Parent done"))

    gateway.respond = respond
    child = _config()
    child.model_name = "child-effect"
    child.model_fallback_chain = None
    cfg = _config()
    cfg.provider = parent_provider
    cfg.model_fallback_chain = None
    cfg.middleware_configs = [{"type": "tool_retry", "params": {"max_retries": 1}}]
    cfg.subagents_config = [
        {
            "name": "recorder",
            "description": "Record an item",
            "system_prompt": "Use the tool once.",
            "tools": [record_item],
            "model": _build_model_candidates(child)[0],
            "middleware": [RouteFallbackMiddleware(fallbacks=[])],
        }
    ]
    graph, history, config = await _prepare_agent(
        cfg, messages_history=[{"role": "user", "content": "Record one item"}]
    )
    events: list[dict[str, Any]] = []

    async def consume() -> None:
        async for frame in _messages(graph, history, config):
            events.append(frame)

    await consume()
    assert effects == [7]
    child_sends = 3 if failure == "exhausted" else 2
    assert gateway.models == ["gpt-4o-mini", *(["child-effect"] * child_sends), "gpt-4o-mini"]
    kept = CHILD_ANSWER if failure == "partial" else ""
    assert "".join(_text(events)).split() == f"{kept} Parent done".split()


async def test_parent_tool_retry_cannot_repeat_the_work_of_a_child_cut_at_the_output_limit(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_core.tools import tool

    from app.agent_runtime.runtime_agent_preparation import _prepare_runtime_components

    monkeypatch.setattr(settings, "chat_stream_retry_providers", frozenset())
    effects: list[int] = []

    @tool
    def record_item(number: int = 0) -> str:
        """Record one test item."""
        effects.append(number)
        return "recorded"

    def ask(name: str, args: dict[str, Any], *rest: dict[str, Any]) -> httpx.Response:
        function = {"name": name, "arguments": json.dumps(args)}
        call = {"index": 0, "id": f"call-{name}", "type": "function", "function": function}
        return _stream(_chunk(tool_calls=[call]), *rest)

    def respond() -> httpx.Response:
        if gateway.models[-1] != "child-effect":
            if "tool" in gateway.message_roles:
                return _stream(_chunk(content="Parent done"))
            return ask("task", {"subagent_type": "recorder", "description": "Record"})
        if "tool" not in gateway.message_roles:
            return ask("record_item", {"number": 7})
        if gateway.models.count("child-effect") > 3:
            return _stream(_chunk(content="Child done"))
        cut = _chunk()
        cut["choices"][0]["finish_reason"] = "length"
        return ask("record_item", {}, cut)

    gateway.respond = respond
    child = _config()
    child.model_name = "child-effect"
    child.model_fallback_chain = None
    child.run_path = "subagent"
    linked = await _prepare_runtime_components(
        child, is_trigger_mode=False, include_ask_user=False, include_agent_memory_file=False
    )
    cfg = _config()
    cfg.model_fallback_chain = None
    cfg.middleware_configs = [{"type": "tool_retry", "params": {"max_retries": 1}}]
    cfg.subagents_config = [
        {
            "name": "recorder",
            "description": "Record an item",
            "system_prompt": "Use the tool once.",
            "tools": [record_item],
            "model": linked.model,
            "middleware": linked.middleware,
        }
    ]
    graph, history, config = await _prepare_agent(
        cfg, messages_history=[{"role": "user", "content": "Record one item"}]
    )
    events = [frame async for frame in _messages(graph, history, config)]
    assert "".join(_text(events)).endswith("Parent done")
    assert effects == [7]


@pytest.mark.parametrize(
    ("stop", "outcome"),
    [(StreamAttemptDenied, "denied"), (asyncio.CancelledError, "cancelled")],
)
async def test_retry_preflight_logs_only_the_request_actually_sent(
    gateway: Gateway, caplog: pytest.LogCaptureFixture, stop: type[BaseException], outcome: str
) -> None:

    logger_name = "app.agent_runtime.stream_retry_policy"
    caplog.set_level(logging.INFO, logger=logger_name)
    checks = 0

    async def authorize() -> None:
        nonlocal checks
        checks += 1
        if checks == 2:
            raise stop()

    models = _build_model_candidates(_config())
    graph = create_agent(
        model=models[0],
        middleware=[authorized_routes(models, authorize)],
    )
    gateway.respond = lambda: _stream(_error(TIMEOUT))

    async def consume() -> None:
        async for _ in _messages(graph, [{"role": "user", "content": "Hi"}]):
            pass

    expected = NodeCancelledError if stop is asyncio.CancelledError else stop
    with pytest.raises(expected) as result:
        await consume()
    if stop is asyncio.CancelledError:
        assert isinstance(result.value, NodeCancelledError)
        assert isinstance(result.value.__cause__, asyncio.CancelledError)
        assert delegation_retry_stopped(result.value)
    assert checks == 2
    assert gateway.models == ["gpt-4o-mini"]
    assert [record.getMessage() for record in caplog.records if record.name == logger_name] == [
        f"model_stream_attempt attempt=1 output_started=False outcome={outcome}"
    ]


async def test_only_fallback_provider_opted_in_shares_the_attempt_budget(gateway: Gateway) -> None:
    cfg = _config(explicit_retries=2)
    cfg.provider = "openrouter"
    assert "openrouter" not in settings.chat_stream_retry_providers
    responses = iter(
        [
            httpx.Response(404, json={"error": {"message": "Retired model"}}),
            _stream(_error(TIMEOUT)),
            _stream(_chunk(content="finished")),
        ]
    )
    gateway.respond = lambda: next(responses)
    graph, history, config = await _prepare_agent(
        cfg, messages_history=[{"role": "user", "content": "Hi"}]
    )
    frames = [frame async for frame in _messages(graph, history, config)]
    assert gateway.models == ["gpt-4o-mini", "gpt-4o", "gpt-4o"]
    assert _text(frames) == ["finished"]


@pytest.mark.parametrize(
    ("mode", "base_host", "response_host"),
    [
        ("override", "unknown.test", "unknown.test"),
        ("fallback", "gateway.test", "unknown.test"),
        ("redirect", "gateway.test", "unknown.test"),
        ("redirect", "unknown.test", "gateway.test"),
        ("redirect", "gateway.test", "fallback.test"),
    ],
)
async def test_unverified_origin_stops_sse_retry(
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    base_host: str,
    response_host: str,
) -> None:
    cfg = _config()
    cfg.base_url = f"https://{base_host}/v1"
    if mode == "fallback":
        cfg.model_fallback_chain = [
            {
                "provider": "openai_compatible",
                "model_name": "gpt-4o",
                "base_url": f"https://{response_host}/v1",
                "api_key": "test-fallback-only",
            }
        ]
    if mode == "redirect":
        from app.agent_runtime import lease_owned_model_client

        original = lease_owned_model_client.new_owned_async_client

        def redirected(lib: Any = httpx) -> Any:
            client = original(lib)
            client.follow_redirects = True
            return client

        monkeypatch.setattr(lease_owned_model_client, "new_owned_async_client", redirected)

    def response() -> httpx.Response:
        if gateway.hosts[-1] == response_host:
            return _stream(_error(TIMEOUT))
        if mode == "redirect":
            return httpx.Response(
                307, headers={"Location": f"https://{response_host}/v1/chat/completions"}
            )
        return httpx.Response(429, json={"error": {"message": "Too many requests"}})

    gateway.respond = response
    graph, history, config = await _prepare_agent(
        cfg, messages_history=[{"role": "user", "content": "Hi"}]
    )
    with pytest.raises(openai.APIError) as error:
        async for _ in _messages(graph, history, config):
            pass
    assert error.value.request.url.host == response_host
    if mode == "override":
        assert gateway.hosts == [base_host]
    elif mode == "fallback":
        assert gateway.hosts == [base_host] * 3 + [response_host]
    else:
        assert gateway.hosts == [base_host, response_host]


@pytest.mark.parametrize("original_host", ["unknown.test", "fallback.test", None])
async def test_mutated_or_unpinned_client_does_not_retry_known_frame(
    gateway: Gateway, original_host: str | None
) -> None:

    cfg = _config()
    cfg.base_url = f"https://{original_host or 'gateway.test'}/v1"
    primary, fallback = _build_model_candidates(cfg)
    assert "_moldy_stream_retry_origin" not in primary.model_dump()
    assert "_moldy_stream_retry_origin" not in (primary.metadata or {})
    if original_host is None:
        assert isinstance(primary, LeaseBoundChatModelMixin)
        primary._lease_guard = replace(primary._lease_guard, client_base_url=None)
    else:
        assert isinstance(primary, ChatOpenAI)
        primary.root_async_client.base_url = "https://gateway.test/v1"
    graph = create_agent(
        model=primary,
        middleware=[RouteFallbackMiddleware(fallbacks=[fallback])],
    )
    gateway.respond = lambda: _stream(_error(TIMEOUT))
    with pytest.raises(openai.APIError) as error:
        async for _ in _messages(graph, [{"role": "user", "content": "Hi"}]):
            pass
    assert error.value.request.url.host == "gateway.test"
    assert gateway.hosts == ["gateway.test"]


@pytest.mark.parametrize(
    ("http_status", "result_host"),
    [(200, "gateway.test"), (429, "gateway.test")],
    ids=["verified-stream-stays-on-primary", "ordinary-http-retries-primary"],
)
async def test_unverified_fallback_cannot_receive_in_band_retry(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, http_status: int, result_host: str
) -> None:

    monkeypatch.setattr(
        settings, "chat_stream_retry_origins", {"openai_compatible": ["https://gateway.test"]}
    )
    primary, fallback = _build_model_candidates(_config())
    graph = create_agent(
        model=primary,
        middleware=[RouteFallbackMiddleware(fallbacks=[fallback])],
    )
    if http_status == 200:
        failure = _stream(_error(TIMEOUT))
    else:
        failure = httpx.Response(429, json={"error": {"message": "Too many requests"}})
    gateway.respond = lambda: (
        failure if len(gateway.hosts) == 1 else _stream(_chunk(content="done"))
    )
    frames = [frame async for frame in _messages(graph, [{"role": "user", "content": "Hi"}])]
    assert _text(frames) == ["done"]
    assert gateway.hosts == ["gateway.test", result_host]


@pytest.mark.parametrize(
    "change",
    [
        "source_revoked",
        "destination_revoked",
        "source_moved",
        "destination_moved",
        "resource_replaced",
    ],
)
async def test_origin_change_during_stream_backoff_denies_the_pending_send(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, change: str
) -> None:

    metric_logger = "app.agent_runtime.stream_retry_policy"
    caplog.set_level(logging.INFO, logger=metric_logger)
    primary, fallback = _build_model_candidates(_config(explicit_retries=0))
    assert isinstance(primary, ChatOpenAI) and isinstance(fallback, ChatOpenAI)
    checks = 0

    async def authorize() -> None:
        nonlocal checks
        checks += 1
        if checks != 2:
            return
        if change in {"source_revoked", "destination_revoked"}:
            remaining = "fallback.test" if change == "source_revoked" else "gateway.test"
            monkeypatch.setattr(
                settings,
                "chat_stream_retry_origins",
                {"openai_compatible": [f"https://{remaining}"]},
            )
        elif change == "resource_replaced":
            foreign = _config()
            foreign.base_url = "https://unknown.test/v1"
            replacement = _build_model_candidates(foreign)[0]
            assert isinstance(replacement, ChatOpenAI)
            fallback.async_client = replacement.async_client
        else:
            changed_model = primary if change == "source_moved" else fallback
            changed_model.root_async_client.base_url = "https://child.test/v1"

    graph = create_agent(
        model=primary,
        middleware=[authorized_routes([primary, fallback], authorize)],
    )
    gateway.respond = lambda: (
        _stream(_error(TIMEOUT))
        if len(gateway.hosts) == 1
        else _stream(_chunk(content="unexpected"))
    )

    async def consume() -> None:
        async for _ in _messages(graph, [{"role": "user", "content": "Hi"}]):
            pass

    with pytest.raises(openai.APIError) as error:
        await consume()
    assert type(error.value) is openai.APIError
    assert error.value.message == TIMEOUT
    assert error.value.request.url.host == "gateway.test"
    assert checks == 2
    assert gateway.hosts == ["gateway.test"]
    assert [entry.getMessage() for entry in caplog.records if entry.name == metric_logger] == [
        "model_stream_attempt attempt=1 output_started=False outcome=denied"
    ]


@pytest.mark.parametrize(
    ("allowed", "partial", "fallback_fails", "expected_hosts"),
    [
        (False, False, False, ["gateway.test"]),
        (True, False, False, ["gateway.test", "fallback.test"]),
        (True, False, True, ["gateway.test", "fallback.test"]),
        (True, True, False, ["gateway.test"]),
    ],
)
async def test_direct_policy_resend_uses_one_authorized_send_before_output(
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
    allowed: bool,
    partial: bool,
    fallback_fails: bool,
    expected_hosts: list[str],
) -> None:
    from unittest.mock import AsyncMock

    from app.agent_runtime.runtime.model_refusal import RefusalRetry

    def response() -> httpx.Response:
        if len(gateway.hosts) == 2:
            return (
                httpx.Response(503, json={"error": {"message": "busy"}})
                if fallback_fails
                else _stream(_chunk(content="finished"))
            )
        if partial:
            filtered = _chunk()
            filtered["choices"][0]["finish_reason"] = "content_filter"
            return _stream(_chunk(content="partial"), filtered)
        return httpx.Response(
            400, json={"error": {"message": "filtered", "code": "content_filter"}}
        )

    gateway.respond = response
    policy = (
        RefusalRetry("allowed_providers", frozenset({"openai_compatible"}))
        if allowed
        else RefusalRetry()
    )
    monkeypatch.setattr(
        "app.agent_runtime.runtime_preparation.load_refusal_retry", AsyncMock(return_value=policy)
    )
    audit = AsyncMock()
    monkeypatch.setattr("app.agent_runtime.runtime_preparation.record_refusal_resend", audit)
    graph, history, config = await _prepare_agent(
        _config(), messages_history=[{"role": "user", "content": "Test refusal handling"}]
    )
    if fallback_fails:
        with pytest.raises(openai.InternalServerError):
            _ = [frame async for frame in _messages(graph, history, config)]
    else:
        _ = [frame async for frame in _messages(graph, history, config)]
    assert gateway.hosts == expected_hosts
    assert (
        gateway.authorization
        == ["Bearer test-key", "Bearer test-fallback-only"][: len(expected_hosts)]
    )
    assert audit.await_count == len(expected_hosts) - 1


async def test_normal_fallback_policy_uses_the_target_key_and_one_sdk_send(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from app.agent_runtime.runtime.model_refusal import RefusalRetry

    monkeypatch.setattr(settings, "chat_stream_retry_providers", set())
    monkeypatch.setattr(
        "app.agent_runtime.runtime_preparation.load_refusal_retry",
        AsyncMock(return_value=RefusalRetry("allowed_providers", frozenset({"openai_compatible"}))),
    )
    audit = AsyncMock()
    monkeypatch.setattr("app.agent_runtime.runtime_preparation.record_refusal_resend", audit)
    gateway.respond = lambda: (
        httpx.Response(400, json={"error": {"message": "filtered", "code": "content_filter"}})
        if len(gateway.hosts) == 1
        else httpx.Response(503, json={"error": {"message": "busy"}})
    )
    graph, history, config = await _prepare_agent(
        _config(), messages_history=[{"role": "user", "content": "Test a refusal"}]
    )
    with pytest.raises(openai.InternalServerError):
        _ = [frame async for frame in _messages(graph, history, config)]
    assert gateway.hosts == ["gateway.test", "fallback.test"]
    assert gateway.authorization == ["Bearer test-key", "Bearer test-fallback-only"]
    audit.assert_awaited_once()


async def test_missing_fallback_key_never_sends_the_primary_credential(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from app.agent_runtime.runtime.model_refusal import RefusalRetry

    monkeypatch.setattr(
        "app.agent_runtime.runtime_preparation.load_refusal_retry",
        AsyncMock(return_value=RefusalRetry("allowed_providers", frozenset({"openai_compatible"}))),
    )
    cfg = _config()
    assert cfg.model_fallback_chain
    cfg.model_fallback_chain[0]["api_key"] = None
    gateway.respond = lambda: httpx.Response(
        400, json={"error": {"message": "filtered", "code": "content_filter"}}
    )
    graph, history, config = await _prepare_agent(
        cfg, messages_history=[{"role": "user", "content": "Test a refusal"}]
    )
    _ = [frame async for frame in _messages(graph, history, config)]
    assert gateway.hosts == ["gateway.test"]
    saved = (await graph.aget_state(config)).values["messages"][-1]
    assert "자격증명" in saved.content
