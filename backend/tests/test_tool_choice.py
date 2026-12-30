"""Claude models that answer a forced tool with a 400 error are asked with ``auto`` instead."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import httpx2
import openai
import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime import agent_invoke_runner, agent_stream_runner, model_provider_builders
from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.structured_output import OUTPUT_TOOL, StructuredOutcome, response_format_for
from app.agent_runtime.tool_choice import supports_forced_tool
from app.llm_gateway.contracts import NullLedger
from app.services.system_credential_resolver import ResolvedSystemModel
from app.team.split import WAIT
from app.team.split_wait import TeamWaitSkippedError, required_wait
from app.workflows import ai_edit, node_steps
from app.workflows.definition import WorkflowDefinition, empty_definition
from tests.anthropic_wire import AnthropicWire, direct_claude, text, tool_use
from tests.authz.lease_provider_wire import model_for, one_wire_for_both_paths
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

NEW_CLAUDE = "claude-sonnet-5-5"
GATEWAY = "https://gateway.example.test/v1"
ANTHROPIC = "https://anthropic.example.test"
TASK = UUID(int=7)
SUMMARY = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
}
QUESTION = {"kind": "question", "message": "어느 단계를 바꿀까요?", "plan": [], "commands": []}


@pytest.mark.parametrize(
    ("name", "supported"),
    [
        ("claude-opus-5-5", False),
        ("claude-sonnet-5-5", False),
        ("claude-sonnet-5.6", False),
        ("anthropic/claude-opus-5.5", False),
        ("us.anthropic.claude-sonnet-5-5-v1:0", False),
        ("claude-fable-5-1", False),
        ("claude-mythos-5-2", False),
        ("claude-opus-6", False),
        ("claude-sonnet-latest", False),
        ("claude_opus_5_5", False),
        ("Claude Sonnet 5.5", False),
        ("claude-opus-5-5v1", False),
        ("claude5.5", False),
        ("claude-5-5-opus", False),
        ("opus-5-5", False),
        ("anthropic/opus-5.5", False),
        ("claude_sonnet_latest", False),
        ("opus", False),
        ("Sonnet-Latest", False),
        ("anthropic/opus", False),
        ("fable_latest", False),
        ("mythos-preview", False),
        ("claude-opus-coder", False),
        ("sonnet:thinking", False),
        ("opus[1m]", False),
        ("sonnet-1m", False),
        ("haiku-latest", True),
        ("claude-opus-5", True),
        ("claude-sonnet-5-20260101", True),
        ("claude-fable-5", True),
        ("claude-sonnet-4-6", True),
        ("claude-3-5-sonnet-20241022", True),
        ("claude-haiku-5-5", True),
        ("claude_opus_5", True),
        ("Claude Sonnet 5 20260101", True),
        ("claude-opus-5v1", True),
        ("claude-opus-5-1m", True),
        ("claude4.6", True),
        ("claude-v2:1", True),
        ("claude-instant-1.2", True),
        ("sonnet-4-6", True),
        ("haiku-5-5", True),
        ("opus-mt-en-ko", True),
        ("dreamgen/opus-v1.2-7b", True),
        ("magnum-opus-35b", True),
        ("magnum-opus", True),
        ("vendor/opus-coder", True),
        ("fable-base", True),
        ("mythos-chat", True),
        ("org/fable-instruct", True),
        ("helsinki-nlp/opus-tatoeba", True),
        ("mythomax", True),
        ("mythos-13b", True),
        ("gpt-6.3-astra", True),
        ("gemini-3.8-flash", True),
        ("openrouter/auto", True),
    ],
)
def test_only_the_claude_models_that_reject_a_forced_tool_are_left_out(
    name: str, supported: bool
) -> None:
    assert supports_forced_tool(name) is supported


def _kind(choice: Any) -> Any:
    return choice.get("type") if isinstance(choice, dict) else choice


class Strict(AnthropicWire):
    """Answer in either wire form, and answer a forced tool with the error of the newest models."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        super().__init__(*([block] for block in answers))
        self.bodies: list[dict[str, Any]] = []
        self.rejects = True

    def _rejected(self, content: bytes) -> bool:
        body = json.loads(content)
        self.bodies.append(body)
        return self.rejects and _kind(body.get("tool_choice")) not in (None, "auto", "none")

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self._rejected(request.content):
            error = {"type": "invalid_request_error", "message": "tool_choice must be auto"}
            return httpx2.Response(400, json={"type": "error", "error": error})
        return super().__call__(request)

    def completions(self, request: httpx2.Request) -> httpx2.Response:
        if self._rejected(request.content):
            return httpx2.Response(400, json={"error": {"message": "tool_choice must be auto"}})
        [block] = self.answers[len(self.bodies) - 1]
        message: dict[str, Any] = {"role": "assistant", "content": block.get("text")}
        if block["type"] == "tool_use":
            function = {"name": block["name"], "arguments": json.dumps(block["input"])}
            message["tool_calls"] = [{"id": block["id"], "type": "function", "function": function}]
        return httpx2.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 1,
                "model": self.bodies[-1]["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            },
        )

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch, provider: str) -> Iterator[None]:
        with (
            direct_claude(monkeypatch, self)
            if provider == "anthropic"
            else one_wire_for_both_paths(monkeypatch, self.completions)
        ):
            yield


@tool
def find_meeting(day: str) -> str:
    """Find a meeting on a day."""
    return day


@pytest.mark.parametrize("leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"])
@pytest.mark.parametrize("provider", ["anthropic", "openai_compatible", "openrouter", "custom"])
@pytest.mark.parametrize(
    ("model_name", "choice", "sent"),
    [
        (NEW_CLAUDE, "any", "auto"),
        (NEW_CLAUDE, "find_meeting", "auto"),
        (NEW_CLAUDE, {"type": "tool", "name": "find_meeting"}, "auto"),
        (NEW_CLAUDE, "auto", "auto"),
        (NEW_CLAUDE, None, None),
        ("claude-haiku-5-5", "find_meeting", "forced"),
        ("claude-sonnet-5", "find_meeting", "forced"),
    ],
)
async def test_every_connection_asks_a_claude_model_the_way_it_accepts(
    monkeypatch: pytest.MonkeyPatch,
    leased: bool | str,
    provider: str,
    model_name: str,
    choice: Any,
    sent: str | None,
) -> None:
    server = Strict(text("회의가 없습니다."))
    server.rejects = sent != "forced"
    base = ANTHROPIC if provider == "anthropic" else GATEWAY
    with server.serve(monkeypatch, provider):
        async with model_for(leased, provider, base, model_name) as model:
            await model.bind_tools([find_meeting], tool_choice=choice).ainvoke("회의를 찾아 줘")
    kind = _kind(server.bodies[-1].get("tool_choice"))
    assert ("forced" if kind in ("tool", "function") else kind) == sent


@pytest.mark.parametrize("leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"])
@pytest.mark.parametrize("model_name", ["gpt-6-astra", "gpt-5.6-sol"])
@pytest.mark.parametrize(
    ("provider", "base", "path"),
    [
        ("openai_compatible", GATEWAY, "/v1/chat/completions"),
        ("openrouter", GATEWAY, "/v1/chat/completions"),
        ("custom", GATEWAY, "/v1/chat/completions"),
        ("openai", None, "/v1/responses"),
    ],
)
async def test_a_forced_tool_reaches_the_endpoint_that_serves_the_model(
    monkeypatch: pytest.MonkeyPatch,
    leased: bool | str,
    model_name: str,
    provider: str,
    base: str | None,
    path: str,
) -> None:
    asked: list[tuple[str, Any]] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        asked.append((request.url.path, json.loads(request.content)["tool_choice"]))
        return httpx2.Response(400, json={"error": {"message": "stop here"}})

    with one_wire_for_both_paths(monkeypatch, refuse):
        async with model_for(leased, provider, base, model_name) as model:
            bound = model.bind_tools([find_meeting], tool_choice="find_meeting")
            with pytest.raises(openai.BadRequestError):
                await bound.ainvoke("회의를 찾아 줘")
    name = {"name": "find_meeting"}
    forced = name if path == "/v1/responses" else {"function": name}
    assert asked == [(path, {"type": "function", **forced})]


@pytest.mark.parametrize("provider", ["openai", "openai_compatible", "openrouter", "custom"])
def test_every_openai_form_connection_uses_the_outbound_client(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    ready, ready_sync = httpx2.AsyncClient(), httpx2.Client()
    monkeypatch.setattr(
        model_provider_builders, "outbound_model_http_clients", lambda **_: (ready_sync, ready)
    )
    base = "https://api.openai.com/v1" if provider == "openai" else GATEWAY
    model: Any = model_provider_builders.create_chat_model(provider, "m", "test", base)
    assert (model.http_async_client, model.http_client) == (ready, ready_sync)
    assert model.openai_api_base == base


both_forms = pytest.mark.parametrize(
    ("provider", "base"),
    [("anthropic", ANTHROPIC), ("openai_compatible", GATEWAY)],
    ids=["anthropic", "gateway"],
)
text_first = pytest.mark.parametrize(
    "first", [[], [text("먼저 글로 답합니다.")]], ids=["tool", "text first"]
)


@pytest.fixture
def system_model(monkeypatch: pytest.MonkeyPatch) -> Any:
    def use(provider: str, base: str) -> None:
        resolved = ResolvedSystemModel(provider, NEW_CLAUDE, "test", base)
        monkeypatch.setattr("app.database.async_session", TestSession)
        monkeypatch.setattr("app.llm_gateway.credentials.PostgresLedger", lambda **_: NullLedger())
        monkeypatch.setattr(
            "app.services.system_credential_resolver.resolve_system_model",
            AsyncMock(return_value=resolved),
        )

    return use


@both_forms
@text_first
async def test_a_model_step_finishes_when_the_tool_cannot_be_forced(
    monkeypatch: pytest.MonkeyPatch,
    system_model: Any,
    provider: str,
    base: str,
    first: list[dict[str, Any]],
) -> None:
    system_model(provider, base)
    server = Strict(*first, tool_use(OUTPUT_TOOL, {"summary": "환불 요청"}))
    with server.serve(monkeypatch, provider):
        call, _ = await node_steps.system_model(unit_context(TEST_USER_ID))
        outcome, _, _ = await node_steps.ask(call, "Answer.", "요약해 주세요.", SUMMARY)
    assert outcome == StructuredOutcome("ok", {"summary": "환불 요청"})


@both_forms
@text_first
async def test_ai_editing_finishes_when_the_tool_cannot_be_forced(
    monkeypatch: pytest.MonkeyPatch,
    system_model: Any,
    provider: str,
    base: str,
    first: list[dict[str, Any]],
) -> None:
    system_model(provider, base)
    server = Strict(*first, tool_use(ai_edit.TOOL_NAME, QUESTION))
    with server.serve(monkeypatch, provider):
        call, _ = await ai_edit.system_edit_model(unit_context(TEST_USER_ID))
        definition = WorkflowDefinition.model_validate(empty_definition())
        proposal = await ai_edit.propose(definition, [], "고쳐 주세요.", [], model=call)
    assert (proposal.kind, proposal.message) == ("question", QUESTION["message"])


@both_forms
@text_first
@pytest.mark.parametrize("leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"])
async def test_an_agent_step_finishes_when_the_tool_cannot_be_forced(
    monkeypatch: pytest.MonkeyPatch,
    leased: bool | str,
    provider: str,
    base: str,
    first: list[dict[str, Any]],
) -> None:
    cfg = AgentConfig(
        provider=provider,
        model_name=NEW_CLAUDE,
        api_key=None,
        base_url=base,
        system_prompt="",
        tools_config=[],
        thread_id="00000000-0000-0000-0000-000000000001",
        org_context=unit_context(TEST_USER_ID),
    )
    cfg.output_schema = SUMMARY
    server = Strict(*first, tool_use(OUTPUT_TOOL, {"summary": "환불 요청"}))
    with server.serve(monkeypatch, provider):
        async with model_for(leased, provider, base, NEW_CLAUDE) as model:
            graph = build_agent(
                model,
                [],
                "Answer.",
                middleware=[EmptyContentRetryMiddleware(max_retries=1)],
                response_format=response_format_for(SUMMARY),
            )
            prepared = (graph, [HumanMessage("요약해 주세요.")], {"configurable": {}})
            monkeypatch.setattr(
                agent_stream_runner, "_prepare_agent", AsyncMock(return_value=prepared)
            )
            result = await agent_invoke_runner.execute_agent_invoke_structured(cfg, [])
    assert result.outcome == StructuredOutcome("ok", {"summary": "환불 요청"})


class MustWait(AgentMiddleware):
    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        return await required_wait(request, handler, TASK)


@tool(WAIT, return_direct=True)
def wait(task_id: str) -> str:
    """Wait for a task."""
    return task_id


@both_forms
@pytest.mark.parametrize("leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"])
@pytest.mark.parametrize("texts", [0, 1, 2], ids=["tool", "text first", "text twice"])
async def test_a_required_wait_finishes_when_the_tool_cannot_be_forced(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, provider: str, base: str, texts: int
) -> None:
    server = Strict(*[text("답입니다.")] * texts, tool_use(WAIT, {"task_id": str(TASK)}))
    with server.serve(monkeypatch, provider):
        async with model_for(leased, provider, base, NEW_CLAUDE) as model:
            agent = create_agent(
                model,
                [wait, find_meeting],
                middleware=[MustWait()],
                checkpointer=InMemorySaver(),
            )
            run = agent.ainvoke(
                {"messages": [HumanMessage("정리해 주세요.")]},
                {"configurable": {"thread_id": "wait"}},
                durability="sync",
            )
            if texts == 2:
                with pytest.raises(TeamWaitSkippedError):
                    await run
            else:
                assert (await run)["messages"][-1].content == str(TASK)
