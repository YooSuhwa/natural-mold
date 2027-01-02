from contextlib import nullcontext
from itertools import pairwise

import pytest
from langchain.agents.middleware.types import ModelRequest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent_runtime.moldy_budget import (
    MainHistory,
    MainInputLimitExceeded,
    TakenLength,
    _sending,
    calculate,
    cap,
    estimate,
    reduce_history,
)


def prompt(messages, *, limit=128000, **kw):
    model = FakeListChatModel(
        responses=["ok"], profile={"max_input_tokens": limit} if limit else None
    )
    return ModelRequest(model=model, messages=messages, tools=[], **kw)


def test_budget_includes_reserves_prompt_and_tool_schema():
    r = prompt([HumanMessage(content="x")], model_settings={"max_tokens": 25600})
    assert cap(r) == 96000
    object.__setattr__(r.model, "_moldy_native_input_limit", 64000)
    assert cap(r) == 64000
    heavy = r.override(
        system_message=SystemMessage(content="z" * 1000),
        tools=[{"type": "function", "function": {"name": "alpha", "description": "t" * 1800}}],
    )
    assert estimate(heavy) > estimate(r) + 500
    with pytest.raises(ContextOverflowError):
        cap(prompt([], limit=0))


@pytest.mark.parametrize(("boundary", "expected"), [(60, 1), (70, 2), (75, 3), (80, 4), (90, 5)])
def test_budget_edges(boundary, expected):
    assert calculate(boundary * 960 - 1, 96000) == expected - 1
    assert calculate(boundary * 960, 96000) == expected


def exchange(i):
    return [
        HumanMessage(content=f"요청{i}", id=f"u{i}"),
        AIMessage(content="답변" * 340, id=f"a{i}"),
    ]


def test_multiple_restarts_keep_question_and_tool_pairs():
    messages = []
    for n in range(10):
        messages.extend([m for i in range(10) for m in exchange(n * 10 + i)])
        last = HumanMessage(content=f"최근 발화{n}", id=f"current{n}")
        call = AIMessage(content="", tool_calls=[{"name": "lookup", "id": "result", "args": {}}])
        r = prompt([*messages, last, call], limit=3500)
        one = reduce_history(r)
        two = reduce_history(r)
        assert one.cutoff > 0 and one == two
        assert one.request.messages[-2:] == [last, call]
        assert len(r.messages) == 20 * (n + 1) + 2
        assert estimate(one.request) < cap(r) * 0.9
        assert one.request.system_message == r.system_message


def test_ninety_turns_keep_the_cut_until_a_whole_step_is_added():
    history, sent, turns = [], [], []
    for i in range(90):
        turns.append(len(history))
        history.append(HumanMessage(id=f"u{i}", content=f"요청{i}"))
        sent.append(reduce_history(prompt([*history])).request.messages)
        call = {"name": "lookup", "id": f"t{i}", "args": {}}
        history += [
            AIMessage(id=f"c{i}", content="", tool_calls=[call]),
            ToolMessage(id=f"r{i}", content="결과" * 500, tool_call_id=f"t{i}"),
        ]
        selection = reduce_history(prompt([*history]))
        sent.append(selection.request.messages)
        last_three = history[turns[max(0, i - 2)] :]
        assert selection.request.messages[-len(last_three) :] == last_three
        history.append(AIMessage(id=f"a{i}", content="답변" * 700))
    continued = [later[: len(earlier)] == earlier for earlier, later in pairwise(sent)]
    assert len(sent[-1]) < len(history) // 2
    assert len(continued) == 179 and sum(continued) >= 174


async def test_results_between_ninety_turns_keep_the_start_of_the_chat(monkeypatch):
    """A result turn records nothing, so it can only miss the start that it would move itself."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.agent_runtime.moldy_budget import prepare
    from app.agent_runtime.moldy_platform import PlatformRead, tool
    from app.chat_recovery import fence

    run = SimpleNamespace(
        contract_version=1, turn_input_id=None, reference_input_id=None, main_access=False
    )
    kept = []

    async def record(_, boundary):
        kept.append(boundary.topics)
        return True

    async def recorded(_, boundary):
        return kept[-1:] == [boundary.topics]

    monkeypatch.setattr(fence, "current_run_fence", lambda: run)
    monkeypatch.setattr(fence, "earlier_materials", AsyncMock(return_value={}))
    monkeypatch.setattr(fence, "visible_main_messages", AsyncMock(return_value=None))
    monkeypatch.setattr(fence, "boundary_recorded", recorded)
    monkeypatch.setattr(PlatformRead, "record", record)
    reads = tool(AsyncMock())
    turns = [(i, result) for i in range(90) for result in (False, True)[: 1 + (i % 5 == 4)]]

    async def moved(*, delivered: bool) -> set[int]:
        history, sent = [], []
        for i, result in turns:
            run.result_notice = result and delivered
            history.append(HumanMessage(id=f"u{i}{result}", content=f"요청{i}"))
            sent.append((await prepare(prompt([*history]).override(tools=[reads]))).messages)
            history.append(AIMessage(id=f"a{i}{result}", content="답변" * 1400))
        steps = enumerate(pairwise(sent), 1)
        return {n for n, (earlier, later) in steps if later[: len(earlier)] != earlier}

    asked, delivered = await moved(delivered=False), await moved(delivered=True)
    results = {n for n, (_, result) in enumerate(turns) if result}
    assert asked and any(n > min(asked) for n in results - asked)
    assert asked <= delivered and delivered - asked <= {n + 1 for n in asked & results}


def test_large_tool_excerpt_does_not_replace_checkpoint_or_latest_instruction():
    large = ToolMessage(content="output" * 5000, tool_call_id="abc")
    current = HumanMessage(content="질문")
    call = AIMessage(content="", tool_calls=[{"name": "lookup", "id": "abc", "args": {}}])
    r = prompt([current, call, large], limit=6000)
    result = reduce_history(r)
    assert result.request.messages[:2] == [current, call]
    last = result.request.messages[-1]
    assert isinstance(last, ToolMessage)
    assert last.tool_call_id == "abc"
    assert len(result.request.messages[-1].text) < 3000
    assert r.messages[-1].text == "output" * 5000
    with pytest.raises(ContextOverflowError):
        reduce_history(prompt([HumanMessage(content="instruction" * 5000)], limit=6000))


@pytest.mark.parametrize(
    ("protected", "small_output"), [(True, True), (True, False), (False, True)]
)
async def test_live_graph_retains_full_checkpoint_without_overflowing_the_model(
    protected, small_output
):
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime.moldy_platform import tool
    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.services.moldy_platform import read
    from tests.test_conversation_gate_model import POLICY, _build_agent, _config, _RecordingModel

    model = _RecordingModel(
        profile={"max_input_tokens": 12000, "max_output_tokens": 1024 if small_output else 3600},
        responses=[AIMessage(content="reply")],
    )
    from dataclasses import replace

    from langchain_core.tools import BaseTool

    tools: list[BaseTool] = [tool(read)]
    args = (model, tools, "System")
    saver = InMemorySaver()
    graph = (
        _build_agent(
            *args, conversation_gate=replace(POLICY, surface="web_chat"), checkpointer=saver
        )
        if protected
        else build_agent(*args, checkpointer=saver)
    )
    config = _config()
    history = [msg for i in range(30) for msg in exchange(i)]
    history.append(HumanMessage(id="question", content="오늘 요청"))
    if not small_output:
        with pytest.raises(ContextOverflowError):
            await graph.ainvoke({"messages": history}, config)
        assert model.seen == []
        return
    result = await graph.ainvoke({"messages": history}, config)
    assert len(model.seen) == 1
    assert len(model.seen[0]) < 12
    assert model.seen[0][-1].content == "오늘 요청"
    assert result["messages"][-1].content == "reply"
    assert len(result["messages"]) == 62
    state = await graph.aget_state(config)
    assert [m.id for m in state.values["messages"][:-1]] == [m.id for m in history]


async def test_unavailable_provenance_drops_old_excerpts_without_dropping_latest():
    from app.agent_runtime.moldy_budget import prepare

    messages = [message for i in range(12) for message in exchange(i)]
    messages.append(HumanMessage(content="현재 요청"))
    request = prompt(messages, limit=3000)
    prepared = await prepare(request)
    assert prepared.messages[-1].content == "현재 요청"
    assert prepared.messages[0].content == "이전 대화에서 확인하지 못한 내용은 다시 질문하세요."
    assert len(messages) == 25


@pytest.mark.parametrize("too_large", [False, True])
async def test_overflow_records_rotation_only_if_latest_will_fit(monkeypatch, too_large):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.agent_runtime.moldy_budget import prepare
    from app.agent_runtime.moldy_platform import Boundary, PlatformRead, tool
    from app.chat_recovery import fence

    stub = SimpleNamespace(
        contract_version=1,
        turn_input_id=None,
        reference_input_id=None,
        result_notice=False,
        main_access=False,
    )
    monkeypatch.setattr(fence, "current_run_fence", lambda: stub)
    monkeypatch.setattr(fence, "earlier_materials", AsyncMock(return_value={}))
    monkeypatch.setattr(fence, "visible_main_messages", AsyncMock(return_value=None))
    record = AsyncMock(return_value=True)
    monkeypatch.setattr(PlatformRead, "record", record)
    messages = [
        HumanMessage(content="이전" * 9000),
        HumanMessage(content="설명" * (9000 if too_large else 1)),
    ]
    request = prompt(messages, limit=4000).override(tools=[tool(AsyncMock())])
    with pytest.raises(ContextOverflowError):
        await prepare(request)
    if too_large:
        record.assert_not_awaited()
    else:
        record.assert_awaited_once_with(Boundary(0, (), overflow=True))


@pytest.mark.parametrize("protected", [True, False])
@pytest.mark.parametrize("oversized_input", [False, True])
async def test_default_retries_check_the_final_main_prompt_after_compaction(
    protected, oversized_input
):
    from dataclasses import replace

    from langchain_core.tools import BaseTool
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime.moldy_platform import tool
    from app.agent_runtime.runtime.reliability import _build_default_reliability_middleware
    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.services.moldy_platform import read
    from tests.test_conversation_gate_model import POLICY, _build_agent, _config, _RecordingModel

    model = _RecordingModel(
        profile={"max_input_tokens": 32000, "max_output_tokens": 2048},
        responses=[AIMessage(content="답변")],
    )
    tools: list[BaseTool] = [tool(read)]
    middleware = _build_default_reliability_middleware([model], configured_types=set())
    saver = InMemorySaver()
    args = (model, tools, "System")
    graph = (
        _build_agent(
            *args,
            middleware=middleware,
            conversation_gate=replace(POLICY, surface="web_chat"),
            checkpointer=saver,
        )
        if protected
        else build_agent(*args, middleware=middleware, checkpointer=saver)
    )
    history = [m for i in range(100) for m in exchange(i)]
    question = HumanMessage(
        id="question",
        content="독서모임에서 발표하겠습니다.\n" * 4000 if oversized_input else "새 요청",
    )
    config = _config()
    if oversized_input:
        assert len(question.text) == 64_000
        with pytest.raises(ContextOverflowError):
            await graph.ainvoke({"messages": [*history, question]}, config)
        assert not model.seen
        return
    await graph.ainvoke({"messages": [*history, question]}, config)
    assert len(model.seen) == 1
    assert len(model.seen[0]) < 20
    assert model.seen[0][-1].text == question.text
    state = await graph.aget_state(config)
    assert [m.id for m in state.values["messages"][:-1]] == [m.id for m in [*history, question]]


@pytest.mark.parametrize("protected", [True, False])
async def test_final_budget_includes_context_added_inside_the_retry_stack(protected):
    from collections.abc import Awaitable, Callable
    from dataclasses import replace
    from typing import Any

    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.tools import BaseTool
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime.moldy_platform import tool
    from app.agent_runtime.runtime.model_refusal import ProviderRefusalMiddleware
    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.services.moldy_platform import read
    from tests.test_conversation_gate_model import POLICY, _build_agent, _config, _RecordingModel

    class AddLargePrompt(AgentMiddleware):
        async def awrap_model_call(
            self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
        ) -> Any:
            return await handler(
                request.override(system_message=SystemMessage(content="내용 " * 9500))
            )

    model = _RecordingModel(
        profile={"max_input_tokens": 12000, "max_output_tokens": 1024},
        responses=[AIMessage(content="not expected")],
    )
    tools: list[BaseTool] = [tool(read)]
    args = (model, tools, "System")
    middleware: list[Any] = [ProviderRefusalMiddleware(), AddLargePrompt()]
    saver = InMemorySaver()
    graph = (
        _build_agent(
            *args,
            middleware=middleware,
            conversation_gate=replace(POLICY, surface="web_chat"),
            checkpointer=saver,
        )
        if protected
        else build_agent(*args, middleware=middleware, checkpointer=saver)
    )
    with pytest.raises(ContextOverflowError):
        await graph.ainvoke({"messages": [HumanMessage(id="question", content="hello")]}, _config())
    assert not model.seen


@pytest.mark.parametrize(
    ("limit", "expected"), [(0, "moldy_input_limit_missing"), (8192, "moldy_input_limit_exceeded")]
)
async def test_main_first_turn_overflow_survives_protection_without_dispatch(limit, expected):
    from unittest.mock import AsyncMock

    from ag_ui.core import RunErrorEvent

    from app.agent_runtime.ag_ui_v1_outcomes import PendingInterrupts, run_terminal_event
    from app.agent_runtime.moldy_budget import MainHistory, recheck
    from app.agent_runtime.run_error_codes import protected_stream_error, run_error_code

    ask = HumanMessage(content="비공개 표식")
    tools = [
        {"type": "function", "function": {"name": f"tool{i}", "description": "x" * 1100}}
        for i in range(15)
    ]
    request = prompt([ask], limit=limit).override(tools=[*tools])
    handler = AsyncMock()
    with pytest.raises(ContextOverflowError) as initial:
        await MainHistory().awrap_model_call(request, handler)
    handler.assert_not_awaited()
    with pytest.raises(ContextOverflowError) as checked:
        recheck(request)
    wrapped = RuntimeError("private endpoint diagnostic")
    wrapped.__cause__ = initial.value
    for err in (initial.value, checked.value, wrapped, protected_stream_error(wrapped)):
        assert run_error_code(err, "stream_error") == expected
    safe = protected_stream_error(protected_stream_error(wrapped))
    assert run_error_code(safe, "runtime_error") == expected
    event = run_terminal_event("thread", "run", "failed", PendingInterrupts(), error_code=expected)
    assert isinstance(event, RunErrorEvent) and event.code == expected
    assert all(
        value not in event.model_dump_json()
        for value in ("비공개 표식", "private endpoint diagnostic")
    )
    assert request.messages == [ask]
    assert len(request.tools) == 15


@pytest.mark.parametrize(
    ("turns", "error", "lengths"),
    [
        (3, ContextOverflowError("too long"), [7, 2]),
        (0, ContextOverflowError("too long"), [1]),
        (3, MainInputLimitExceeded("too long"), [7]),
        (3, ValueError("bad tool"), [7]),
    ],
    ids=["long chat", "long question", "own limit", "another error"],
)
async def test_only_a_chat_that_the_model_finds_too_long_is_sent_again_shorter(
    turns, error, lengths
):
    asked = HumanMessage("이어서 정리해 주세요", id="asked")
    messages = [*(m for i in range(turns) for m in exchange(i)), asked]
    sent = []

    async def refuse(request):
        sent.append(request.messages)
        raise error

    with pytest.raises(type(error)):
        await MainHistory().awrap_model_call(prompt(messages), refuse)
    assert [len(m) for m in sent] == lengths
    assert all(m[-1] is asked for m in sent)


@pytest.mark.parametrize("last", [None, ValueError("bad tool")], ids=["answered", "failed"])
async def test_what_was_sent_is_forgotten_once_the_call_ends(last):
    """A protected chat reads it further inside, where a later call must not find an older one."""
    length = TakenLength()
    ends = [ContextOverflowError("too long"), last]
    seen = []

    async def call():
        sending = _sending.get()
        assert sending
        seen.append(sending.shorter)
        if error := ends.pop(0):
            raise error

    with pytest.raises(ValueError, match="bad tool") if last else nullcontext():
        await length.send(call)
    assert seen == [False, True] and _sending.get() is None


def test_provider_overflow_is_not_a_local_limit_decision():
    from app.agent_runtime.run_error_codes import protected_stream_error, run_error_code

    error = ContextOverflowError("private diagnostic: moldy_input_limit_missing")
    assert run_error_code(error, "runtime_error") == "provider_context_exceeded"
    safe = protected_stream_error(error)
    assert "private diagnostic" not in str(safe)
    assert run_error_code(safe, "stream_error") == "provider_context_exceeded"
