"""A provider can report usage and a safety refusal in the same successful HTTP response."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.exceptions import ModelRefusalError
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.runtime.model_refusal import (
    MODEL_REFUSAL,
    ProviderRefusalMiddleware,
    RefusalNoticeMiddleware,
)
from app.llm_gateway.contracts import LLMErrorKind
from app.llm_gateway.middleware import RouteFallbackMiddleware
from tests.llm_gateway.fakes import ANSWERS, Cut, Hang, Notes, Provider, frame, model


def _assert_free_refusal(notes: Notes) -> None:
    [outcome] = notes.closed
    assert outcome.state == "failed" and outcome.final
    assert outcome.failure and outcome.failure.kind is LLMErrorKind.REFUSAL
    assert outcome.usage is None and not outcome.estimated


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_a_filtered_answer_reaches_the_refusal_handler_without_a_charge(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ANSWERS[provider]

    def filtered(text: str) -> dict[str, Any]:
        answer = original(text)
        if provider == "openai":
            answer["choices"][0]["finish_reason"] = "content_filter"
        elif provider == "anthropic":
            answer["stop_reason"] = "refusal"
        else:
            answer["candidates"][0]["finishReason"] = "SAFETY"
        return answer

    monkeypatch.setitem(ANSWERS, provider, filtered)
    wire = Provider("가상 응답").install(monkeypatch)
    notes = Notes()
    backup = "openai" if provider != "openai" else "anthropic"
    middleware: list[Any] = [
        RouteFallbackMiddleware([model(backup, notes)]),
        ProviderRefusalMiddleware(),
    ]
    agent = create_agent(
        model(provider, notes), middleware=middleware, checkpointer=InMemorySaver()
    )

    with pytest.raises(ModelRefusalError):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="가상 재고")]},
            config={"configurable": {"thread_id": "filtered-answer"}},
            durability="sync",
        )

    assert wire.hosts == [f"{provider}.example.test"]
    _assert_free_refusal(notes)


async def test_a_stream_can_report_the_refusal_separately_from_its_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    end = frame()
    end["choices"][0]["finish_reason"] = "content_filter"
    usage = frame() | {"choices": [], "usage": ANSWERS["openai"]("")["usage"]}
    Provider([frame("가상 응답"), end, usage, "[DONE]"]).install(monkeypatch)
    notes = Notes()

    pieces = [piece async for piece in model("openai", notes).astream("가상 재고")]

    assert "".join(piece.text for piece in pieces) == "가상 응답"
    assert any(piece.response_metadata.get("finish_reason") == "content_filter" for piece in pieces)
    assert any(piece.usage_metadata for piece in pieces)
    _assert_free_refusal(notes)


@pytest.mark.parametrize("stream", [True, False])
async def test_a_refusal_in_history_or_tool_output_does_not_make_an_answer_free(
    stream: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "거절 유형은 content_filter입니다."
    usage = frame() | {"choices": [], "usage": ANSWERS["openai"]("")["usage"]}
    Provider([frame(text), usage, "[DONE]"] if stream else text).install(monkeypatch)
    notes = Notes()
    history = [
        HumanMessage(content="refusal은 어떤 뜻인가요?"),
        AIMessage(content="", response_metadata={"finish_reason": "content_filter"}),
        HumanMessage(content="기록을 확인해 주세요."),
        AIMessage(content="", tool_calls=[{"name": "lookup", "args": {}, "id": "c1"}]),
        ToolMessage(content='{"type":"refusal"}', tool_call_id="c1"),
    ]
    chat = model("openai", notes)

    if stream:
        result = "".join([chunk.text async for chunk in chat.astream(history)])
    else:
        result = (await chat.ainvoke(history)).text

    assert result == text
    [outcome] = notes.closed
    assert outcome.state == "success" and outcome.failure is None
    assert outcome.usage and (outcome.usage.tokens_in, outcome.usage.tokens_out) == (10, 4)


@pytest.mark.parametrize("prefix", ["", "중간 응답"])
@pytest.mark.parametrize("interrupted", [True, False])
async def test_a_final_verdict_survives_a_disconnect_without_a_resend(
    prefix: str, interrupted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    end = frame()
    end["choices"][0]["finish_reason"] = "content_filter"
    reply = [frame(prefix), end, Cut if interrupted else "[DONE]"]
    wire = Provider(reply, [frame("두 번째 응답"), "[DONE]"]).install(monkeypatch)
    notes = Notes()
    middleware: list[Any] = [
        RefusalNoticeMiddleware(),
        RouteFallbackMiddleware([model("anthropic", notes)]),
        ProviderRefusalMiddleware(),
    ]
    agent = create_agent(
        model("openai", notes), middleware=middleware, checkpointer=InMemorySaver()
    )
    config: RunnableConfig = {"configurable": {"thread_id": "filtered-stream"}}
    async for _ in agent.astream(
        {"messages": [HumanMessage(content="가상 재고")]},
        config=config,
        stream_mode="messages",
        durability="sync",
    ):
        pass

    assert wire.hosts == ["openai.example.test"]
    final = (await agent.aget_state(config)).values["messages"][-1]
    assert final.response_metadata[MODEL_REFUSAL]["category"] == "content_filter"
    assert "안전 정책" in final.text
    _assert_free_refusal(notes)


@pytest.mark.parametrize("prefix", ["", "중간 응답"])
async def test_cancel_after_a_verdict_still_cancels_the_reader(
    prefix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    end = frame()
    end["choices"][0]["finish_reason"] = "content_filter"
    wire = Provider([frame(prefix), end, Hang]).install(monkeypatch)
    notes = Notes()

    async def read() -> None:
        async for _ in model("openai", notes).astream("가상 재고"):
            pass

    task = asyncio.create_task(read())
    await wire.reached.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert wire.hosts == ["openai.example.test"]
    _assert_free_refusal(notes)
