"""An answer that cannot be used is asked for once more only where nobody else would notice it."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.assistant import assistant_agent
from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.lifetime import model_lifetime
from tests.agent_runtime.test_direct_stream_retry import _config
from tests.agent_runtime.test_direct_stream_retry import gateway as gateway
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.llm_gateway.fakes import ANSWERS, Notes, Provider, frame, model
from tests.llm_gateway.test_chat_runtime import components, invoke

EMPTY_STREAM = [
    frame(""),
    {**frame(), "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
]


def _assistant(monkeypatch: pytest.MonkeyPatch, notes: Notes) -> Any:
    monkeypatch.setattr(assistant_agent.settings, "skill_intake_chat_enabled", False)
    for build in ("build_read_tools", "build_write_tools", "build_clarify_tools"):
        monkeypatch.setattr(assistant_agent, build, lambda *_, **__: [])
    spec = CallSpec("assistant", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    return assistant_agent.compile_assistant(
        cast(Any, MagicMock()),
        uuid4(),
        unit_context(TEST_USER_ID),
        model("openai", notes, spec=spec),
        InMemorySaver(),
    )


QUESTION = {"messages": [HumanMessage("이름을 바꿔 주세요.")]}
THREAD: Any = {"configurable": {"thread_id": "assistant"}}


@pytest.mark.parametrize(
    "answers", [["", "바꿨습니다."], ["", ""]], ids=["recovers", "stays-empty"]
)
async def test_the_assistant_asks_once_more_and_pays_for_both_answers(
    monkeypatch: pytest.MonkeyPatch, answers: list[str]
) -> None:
    wire, notes = Provider(*answers, "보내면 안 됩니다").install(monkeypatch), Notes()

    result = await _assistant(monkeypatch, notes).ainvoke(QUESTION, THREAD, durability="sync")

    assert result["messages"][-1].text == answers[1]
    assert len(wire.sent) == 2
    assert [send for _, _, send in notes.opened] == [1, 1]
    assert [(o.state, o.usage and o.usage.tokens_out) for o in notes.closed] == [
        ("success", 4),
        ("success", 4),
    ]


async def test_a_streamed_empty_answer_of_the_assistant_is_asked_for_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Provider(EMPTY_STREAM, [frame("바꿨습니다."), EMPTY_STREAM[1]]).install(monkeypatch)
    shown = ""
    async for chunk, _ in _assistant(monkeypatch, Notes()).astream(
        QUESTION, THREAD, stream_mode="messages", durability="sync"
    ):
        shown += str(chunk.text)
    assert shown == "바꿨습니다."
    assert len(wire.sent) == 2


@pytest.mark.usefixtures("gateway", "unconfigured_company")
@pytest.mark.parametrize("path", ["chat", "trigger", "api"])
async def test_a_chat_does_not_ask_again_for_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setitem(ANSWERS, "gateway", ANSWERS["openai"])
    wire = Provider("", "보내면 안 됩니다").install(monkeypatch)
    cfg = replace(_config(), run_path=path, model_fallback_chain=None)
    async with model_lifetime():
        assert await invoke(await components(cfg)) == ""
    assert len(wire.sent) == 1
