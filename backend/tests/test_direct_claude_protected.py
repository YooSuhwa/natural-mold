"""A Claude connected directly to Anthropic answers in a web chat that checks its text."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.runtime_agent_builder import build_agent
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.guardrails.middleware import Guard
from app.guardrails.rules import Action, Rule, RuleSet
from tests.anthropic_wire import (
    REDACTED,
    SIGNATURE,
    THINKING,
    AnthropicWire,
    direct_claude,
    text,
    tool_use,
)
from tests.authz.lease_provider_wire import model_for
from tests.claude_requests import cache_marks

pytestmark = pytest.mark.filterwarnings(
    "ignore:The v3 streaming protocol on Pregel is experimental"
)
EMAIL = "fixture.privacy@example.org"
ASKED = ("user", "봄 행사 메모를 저장해 주세요.")
both_paths = pytest.mark.parametrize("leased", [False, True], ids=["chat", "leased"])
both_kinds = pytest.mark.parametrize(
    ("model_name", "thoughts"),
    [
        ("claude-sonnet-4-6", []),
        ("claude-sonnet-5-5", [THINKING]),
        ("claude-sonnet-5-5", [THINKING, REDACTED]),
    ],
    ids=["plain", "thinking", "redacted-thinking"],
)


@tool
def save_note(title: str) -> str:
    """메모를 저장합니다."""
    return f"{title} 저장함"


async def _chat(
    wire: AnthropicWire,
    monkeypatch: pytest.MonkeyPatch,
    *,
    leased: bool = False,
    model_name: str = "claude-sonnet-4-6",
    guard: Guard | None = None,
    middleware: tuple[AgentMiddleware[Any, Any, Any], ...] = (),
) -> tuple[str, list[Any]]:
    """Everything that the browser receives, and the messages that are saved."""
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    thread, run = str(uuid4()), str(uuid4())
    config = {"configurable": {"thread_id": thread, "moldy_run_id": run}}
    saver = ProtectedCheckpointSaver(InMemorySaver(), policy, thread_id=thread, run_id=run)
    errors: list[Any] = []
    with direct_claude(monkeypatch, wire):
        async with model_for(leased, "anthropic", "https://api.example.test", model_name) as model:
            with chat_model_build(policy):
                graph = build_agent(
                    model,
                    [save_note],
                    "System",
                    checkpointer=saver,
                    guard=guard,
                    middleware=list(middleware),
                )
            saver.bind_graph(graph)
            graph = graph.bind(durability="sync")
            sent = "".join(
                [
                    chunk
                    async for chunk in stream_agent_response_langgraph(
                        graph,
                        [HumanMessage("봄 행사 메모를 저장해 주세요.", id=str(uuid4()))],
                        config,
                        run_id=run,
                        error_sink=errors,
                        output_policy=policy,
                    )
                ]
            )
            if errors:
                raise errors[0].error
            state = await graph.aget_state(config)
    return sent, state.values["messages"]


def _guard(action: Action, *stages: str) -> Guard:
    rule = Rule("email", ("common",), frozenset(stages), action, frozenset({"EMAIL"}))  # type: ignore[arg-type]
    return Guard(RuleSet("test", 1, (rule,)), uuid4())


@both_paths
@both_kinds
async def test_claude_answers(
    leased: bool, model_name: str, thoughts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = AnthropicWire([*thoughts, text("저장할 내용을 알려 주세요.")])

    sent, messages = await _chat(wire, monkeypatch, leased=leased, model_name=model_name)

    assert "저장할 내용을 알려 주세요." in _shown(sent)
    assert messages[-1].content == "저장할 내용을 알려 주세요."
    assert SIGNATURE not in sent + repr(messages)
    [request] = wire.requests
    tool_end, (place, instructions), *ends = cache_marks(request)
    assert (tool_end, place, ends) == (("tool", "save_note"), "system", [ASKED])
    assert instructions.startswith("System")


@both_paths
@both_kinds
async def test_claude_uses_a_tool_and_answers_with_its_result(
    leased: bool, model_name: str, thoughts: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = AnthropicWire(
        [*thoughts, text("저장하겠습니다."), tool_use("save_note", {"title": "봄 행사"})],
        [*thoughts, text("저장했습니다.")],
    )

    sent, messages = await _chat(wire, monkeypatch, leased=leased, model_name=model_name)

    assert "저장했습니다." in _shown(sent)
    assert [m.content for m in messages[-3:]] == [
        "저장하겠습니다.",
        "봄 행사 저장함",
        "저장했습니다.",
    ]
    assert SIGNATURE not in sent + repr(messages)
    [_, request] = wire.requests
    called, result = request["messages"][-2:]
    assert [block["type"] for block in called["content"]] == ["text", "tool_use"]
    [block] = result["content"]
    assert (block["type"], block["tool_use_id"]) == ("tool_result", "toolu_01Aa")
    assert cache_marks(request)[2:] == [ASKED, ("user", block["content"][0]["text"])]
    assert "봄 행사 저장함" in block["content"][0]["text"]


@both_paths
async def test_a_masking_rule_hides_private_text(
    leased: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = AnthropicWire([THINKING, text(f"연락처는 {EMAIL} 입니다.")])

    sent, messages = await _chat(wire, monkeypatch, leased=leased, guard=_guard("redact", "output"))

    assert "연락처는" in _shown(sent)
    assert EMAIL not in sent + repr(messages)


@both_paths
async def test_a_blocking_rule_stops_the_answer(
    leased: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = AnthropicWire([THINKING, text(f"연락처는 {EMAIL} 입니다.")])

    with pytest.raises(GateRejected) as stopped:
        await _chat(wire, monkeypatch, leased=leased, guard=_guard("block", "output"))

    assert stopped.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "settings", [{"cache_control": {"type": "ephemeral", "ttl": "1h"}}, {"metadata": {"a": EMAIL}}]
)
async def test_a_setting_that_moldy_did_not_add_is_still_rejected(
    settings: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Adds(AgentMiddleware):
        async def awrap_model_call(
            self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
        ) -> Any:
            return await handler(request.override(model_settings=settings))

    wire = AnthropicWire([text("답")])

    with pytest.raises(GateRejected) as stopped:
        await _chat(wire, monkeypatch, middleware=(Adds(),))

    assert stopped.value.reason == GateReason.UNSUPPORTED_FIELD
    assert not wire.requests


async def test_an_unknown_block_in_the_answer_is_still_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unknown = {"type": "server_tool_use", "id": "srvtoolu_01", "name": "web_search", "input": {}}

    with pytest.raises(GateRejected) as stopped:
        await _chat(AnthropicWire([unknown, text("답")]), monkeypatch)

    assert stopped.value.reason == GateReason.UNSUPPORTED_FIELD


def _shown(sent: str) -> str:
    """The text that the frames carry, whole or in pieces."""
    shown = ""
    for line in sent.splitlines():
        if not line.startswith("data: "):
            continue
        frame = json.loads(line.removeprefix("data: "))
        data = frame["params"]["data"]
        if frame["method"] != "messages" or not isinstance(data, dict):
            continue
        shown += (data.get("delta") or {}).get("text") or ""
        if data.get("type") == "ai" and isinstance(data.get("content"), str):
            shown += data["content"]
    return shown
