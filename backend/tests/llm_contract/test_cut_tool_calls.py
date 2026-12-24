"""A tool call that the output limit cut never runs, however the agent is run."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from copy import deepcopy
from typing import Any
from uuid import uuid4

import httpx
import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.langgraph_stream_ingestion import iter_ingested_protocol_events
from app.agent_runtime.runtime.direct_stream_retry import DirectStreamRetryMiddleware
from app.agent_runtime.runtime.model_refusal import (
    ProviderRefusalMiddleware,
    RefusalNoticeMiddleware,
)
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.runtime.reliability import (
    EmptyContentRetryMiddleware,
    _build_default_reliability_middleware,
)
from app.agent_runtime.runtime_agent_builder import build_agent
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from scripts.record_llm_contract import DONE
from tests.authz.lease_provider_wire import model_for, one_wire_for_both_paths
from tests.llm_contract.recordings import RECORDED

pytestmark = pytest.mark.filterwarnings(
    "ignore:The v3 streaming protocol on Pregel is experimental"
)

BASE_URL = "https://gateway.example.test/v1"
WHOLE = {"title": "봄 행사", "body": "봄 행사는 4월 둘째 주 토요일에 엽니다.", "folder": "공지"}


def _cut(stream: bool) -> Any:
    return RECORDED["cut_tool_call_stream" if stream else "cut_tool_call"]["response"]


def _call(stream: bool, arguments: str, finish_reason: str) -> Any:
    """The recorded cut answer with other arguments and another ending."""
    answer = deepcopy(_cut(stream))
    if not stream:
        [choice] = answer["choices"]
        choice["finish_reason"] = finish_reason
        choice["message"]["tool_calls"][0]["function"]["arguments"] = arguments
        return answer
    for event in answer:
        if event == DONE:
            continue
        [choice] = event["choices"]
        for piece in choice["delta"].get("tool_calls") or []:
            piece["function"]["arguments"], arguments = arguments, ""
        if choice["finish_reason"]:
            choice["finish_reason"] = finish_reason
    return answer


def _whole(stream: bool) -> Any:
    return _call(stream, json.dumps(WHOLE), "tool_calls")


def _unfinished(stream: bool) -> Any:
    """Cut in the middle of the arguments, so that they do not parse."""
    return _call(stream, '{"title": "봄 행사", "body": "봄 행', "length")


def _said_and_cut(stream: bool) -> Any:
    """The same cut call after a sentence, which alone would look like an answer."""
    answer = deepcopy(_cut(stream))
    if stream:
        first = next(event for event in answer if event != DONE and event["choices"])
        first["choices"][0]["delta"]["content"] = "메모를 저장하겠습니다."
    else:
        answer["choices"][0]["message"]["content"] = "메모를 저장하겠습니다."
    return answer


def _blank(stream: bool) -> Any:
    """The limit ended the answer after nothing but line breaks."""
    answer = deepcopy(_cut(stream))
    for event in answer if stream else [answer]:
        if event == DONE:
            continue
        part = event["choices"][0]["delta" if stream else "message"]
        part.pop("tool_calls", None)
        part["content"] = "\n\n"
    return answer


def _said(stream: bool) -> Any:
    return RECORDED["stream" if stream else "answer"]["response"]


async def _web_chat(graph: Any, question: dict[str, Any], config: dict[str, Any]) -> None:
    async for _ in iter_ingested_protocol_events(
        graph, question, config, run_id="run", thread_id="thread"
    ):
        pass


async def _agent_api(graph: Any, question: dict[str, Any], config: dict[str, Any]) -> None:
    async for _ in graph.astream(
        question, config=config, stream_mode="messages", durability="sync"
    ):
        pass


async def _scheduled(graph: Any, question: dict[str, Any], config: dict[str, Any]) -> None:
    await graph.ainvoke(question, config=config, durability="sync")


def _middleware(
    model: BaseChatModel, leased: bool, configured: set[str]
) -> Sequence[AgentMiddleware[Any, Any, Any]]:
    if leased:
        return (
            RefusalNoticeMiddleware(),
            EmptyContentRetryMiddleware(max_retries=1),
            ProviderRefusalMiddleware(),
        )
    return _build_default_reliability_middleware([model], configured_types=configured)


both_paths = pytest.mark.parametrize("leased", [False, True], ids=["chat", "leased"])
every_way_to_run = pytest.mark.parametrize("run", [_web_chat, _agent_api, _scheduled])
GATES = {"open": None, "gated": GatePolicy(uuid4(), "enforce", surface="web_chat")}


@both_paths
@every_way_to_run
@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize(
    ("answers", "saved"),
    [
        pytest.param([_cut, _cut], None, id="cut-twice"),
        pytest.param([_said_and_cut, _said_and_cut], None, id="said-and-cut-twice"),
        pytest.param([_cut, _whole, _said], [WHOLE], id="cut-then-whole"),
        pytest.param([_whole, _said], [WHOLE], id="whole"),
        pytest.param([_said], [], id="text"),
    ],
)
async def test_a_cut_tool_call_never_runs(
    answers: list[Callable[[bool], Any]],
    saved: list[dict[str, str]] | None,
    run: Callable[[Any, dict[str, Any], dict[str, Any]], Awaitable[None]],
    leased: bool,
    gate: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _check_answers(answers, saved, monkeypatch, run=run, leased=leased, gate=gate)


@both_paths
@pytest.mark.parametrize("gate", GATES)
async def test_a_blank_answer_at_the_limit_twice_is_an_error(
    leased: bool, gate: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _check_answers([_blank, _blank], None, monkeypatch, leased=leased, gate=gate)


@both_paths
@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize(
    ("answers", "saved"),
    [
        pytest.param([_unfinished, _unfinished], None, id="twice"),
        pytest.param([_unfinished, _whole, _said], [WHOLE], id="then-whole"),
    ],
)
async def test_a_call_with_unfinished_json_is_asked_for_once_more(
    answers: list[Callable[[bool], Any]],
    saved: list[dict[str, str]] | None,
    leased: bool,
    gate: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _check_answers(answers, saved, monkeypatch, leased=leased, gate=gate)


async def test_an_agent_with_its_own_retry_setting_never_runs_a_cut_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _check_answers([_cut, _cut], None, monkeypatch, configured={"model_retry"})


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("answer", [_cut, _said_and_cut, _unfinished, _blank])
async def test_a_provider_with_its_own_stream_retry_also_ends_with_the_limit_error(
    answer: Callable[[bool], Any], gate: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``CHAT_STREAM_RETRY_PROVIDERS``: that retry replaces ``EmptyContentRetryMiddleware``."""

    async def allowed() -> None:
        return None

    retry = DirectStreamRetryMiddleware(fallbacks=[], check_authority=allowed, initial_delay=0)
    stack = [RefusalNoticeMiddleware(), retry, ProviderRefusalMiddleware()]
    await _check_answers([answer], None, monkeypatch, gate=gate, stack=stack)


async def _check_answers(
    answers: list[Callable[[bool], Any]],
    saved: list[dict[str, str]] | None,
    monkeypatch: pytest.MonkeyPatch,
    *,
    run: Callable[[Any, dict[str, Any], dict[str, Any]], Awaitable[None]] = _web_chat,
    leased: bool = False,
    gate: str = "open",
    configured: set[str] | None = None,
    stack: Sequence[AgentMiddleware[Any, Any, Any]] | None = None,
) -> None:
    """``saved`` are the notes that the run may save; None: it must end with the limit error."""
    notes: list[dict[str, str]] = []
    asked: list[bool] = []

    @tool
    def save_note(title: str = "", body: str = "", folder: str = "") -> str:
        """메모를 저장합니다."""
        notes.append({"title": title, "body": body, "folder": folder})
        return "저장했습니다."

    def respond(request: httpx.Request) -> httpx.Response:
        stream = bool(json.loads(request.content).get("stream"))
        asked.append(stream)
        answer = (answers[len(asked) - 1] if len(asked) <= len(answers) else _said)(stream)
        if not stream:
            return httpx.Response(200, json=answer)
        events = (event if event == DONE else json.dumps(event) for event in answer)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(f"data: {event}\n\n" for event in events),
        )

    config = {"configurable": {"thread_id": "thread"}}
    with one_wire_for_both_paths(monkeypatch, respond):
        async with model_for(leased, "openai_compatible", BASE_URL, "claude-sonnet-5-5") as model:
            with chat_model_build(GATES[gate]):
                graph = build_agent(
                    model,
                    [save_note],
                    "System",
                    middleware=list(stack or _middleware(model, leased, configured or set())),
                    checkpointer=InMemorySaver(),
                )
            question = {"messages": [HumanMessage("봄 행사 메모를 저장해 주세요.")]}
            if saved is None:
                with pytest.raises(OutputLimitError):
                    await run(graph, question, config)
            else:
                await run(graph, question, config)

    assert notes == (saved or [])
    assert len(asked) == len(answers)
