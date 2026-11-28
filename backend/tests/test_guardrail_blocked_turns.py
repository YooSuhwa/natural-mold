"""A blocked turn must not block or leak into the turns after it.

Real agent build with a recording fake model, as in ``test_guardrail_middleware``. All values
are synthetic.
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from app.guardrails.history import PLACEHOLDER, model_copy
from tests.test_guardrail_middleware import SECRET, _model, _run, _stored, _text

BLOCKED_PROMPT = f"이 키로 호출해: {SECRET}"


async def _next_turn(agent: Any, config: RunnableConfig, prompt: str) -> None:
    await agent.ainvoke({"messages": [{"type": "human", "content": prompt}]}, config)


async def test_the_turn_after_a_blocked_secret_reaches_the_model() -> None:
    model = _model(AIMessage(content="안녕하세요!"))
    agent, config, _ = await _run(model, BLOCKED_PROMPT)
    assert model.seen == []

    await _next_turn(agent, config, "안녕")

    assert len(model.seen) == 1
    sent = model.seen[0]
    assert SECRET not in _text(sent)
    assert "안녕" in _text(sent)
    assert (await _stored(agent, config))[-1].content == "안녕하세요!"


async def test_the_block_notice_is_not_sent_to_the_model() -> None:
    model = _model(AIMessage(content="안녕하세요!"))
    agent, config, _ = await _run(model, BLOCKED_PROMPT)

    await _next_turn(agent, config, "안녕")

    assert "가드레일 정책(secrets)" not in _text(model.seen[0])
    # The user still sees the notice in the stored history.
    stored = await _stored(agent, config)
    assert any("가드레일 정책(secrets)" in str(m.content) for m in stored)


async def test_a_blocked_turn_is_not_checked_or_recorded_again() -> None:
    model = _model(AIMessage(content="안녕하세요!"))
    agent, config, guard = await _run(model, BLOCKED_PROMPT)
    blocks = [d for d in guard.decisions if d.action == "block"]

    await _next_turn(agent, config, "안녕")

    assert [d for d in guard.decisions if d.action == "block"] == blocks


async def test_blocked_tool_arguments_do_not_block_the_next_model_call() -> None:
    called: list[str] = []

    @tool
    def send(body: str) -> str:
        """Send a message."""
        called.append(body)
        return "sent"

    call = {"name": "send", "args": {"body": f"key {SECRET}"}, "id": "c1", "type": "tool_call"}
    model = _model(
        AIMessage(content="", tool_calls=[call]),
        AIMessage(content="보내지 않았습니다."),
    )

    agent, config, _ = await _run(model, "메시지를 보내줘", tools=[send])

    assert called == []
    assert len(model.seen) == 2
    second = model.seen[1]
    assert SECRET not in _text(second)
    # The tool call and its result stay paired in the request.
    ai = next(m for m in second if isinstance(m, AIMessage) and m.tool_calls)
    result = next(m for m in second if isinstance(m, ToolMessage))
    assert ai.tool_calls[0]["id"] == result.tool_call_id == "c1"
    assert ai.tool_calls[0]["args"] == {"body": PLACEHOLDER}
    assert (await _stored(agent, config))[-1].content == "보내지 않았습니다."


async def test_a_blocked_tool_result_lets_the_run_continue() -> None:
    @tool
    def fetch(name: str) -> str:
        """Fetch a config value."""
        return f"token={SECRET}"

    call = {"name": "fetch", "args": {"name": "api"}, "id": "c1", "type": "tool_call"}
    model = _model(
        AIMessage(content="", tool_calls=[call]),
        AIMessage(content="값을 가져올 수 없었습니다."),
    )

    agent, config, _ = await _run(model, "설정 값을 알려줘", tools=[fetch])

    assert len(model.seen) == 2
    assert SECRET not in _text(model.seen[1])
    assert SECRET not in _text(await _stored(agent, config))


def test_model_copy_keeps_the_stored_messages_untouched() -> None:
    stored: list[AnyMessage] = [
        HumanMessage(content=BLOCKED_PROMPT, id="h1"),
        AIMessage(
            content="notice",
            id="a1",
            response_metadata={
                "moldy_guardrail_blocked_slots": [{"id": "h1", "kind": "content", "key": []}]
            },
        ),
        HumanMessage(content="안녕", id="h2"),
    ]

    copy = model_copy(stored)

    assert [m.id for m in copy] == ["h1", "h2"]
    assert copy[0].content == PLACEHOLDER
    assert stored[0].content == BLOCKED_PROMPT
    assert len(stored) == 3


async def test_a_refused_secret_is_not_kept_in_clear() -> None:
    model = _model(AIMessage(content="안녕하세요!"))

    agent, config, _ = await _run(model, BLOCKED_PROMPT)

    stored = await _stored(agent, config)
    assert SECRET not in _text(stored)
    assert stored[0].content == "이 키로 호출해: [비밀값]"
    assert isinstance(stored[0], HumanMessage)


async def test_the_run_learns_that_its_own_request_was_refused() -> None:
    from app.guardrails.history import watch_refused_input

    with watch_refused_input() as refused:
        await _run(_model(AIMessage(content="안녕하세요!")), BLOCKED_PROMPT)
    assert refused

    with watch_refused_input() as refused:
        await _run(_model(AIMessage(content="안녕하세요!")), "안녕")
    assert not refused


async def test_a_refused_tool_result_is_not_a_refused_request() -> None:
    from app.guardrails.history import watch_refused_input

    @tool
    def fetch(name: str) -> str:
        """Fetch a config value."""
        return f"token={SECRET}"

    call = {"name": "fetch", "args": {"name": "api"}, "id": "c1", "type": "tool_call"}
    model = _model(
        AIMessage(content="", tool_calls=[call]), AIMessage(content="가져오지 못했습니다.")
    )

    with watch_refused_input() as refused:
        await _run(model, "설정 값을 알려줘", tools=[fetch])

    assert not refused
