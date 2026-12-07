"""A blocked turn must not block or leak into the turns after it.

Real agent build with a recording fake model, as in ``test_guardrail_middleware``. All values
are synthetic.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from app.guardrails.history import PLACEHOLDER, model_copy
from app.guardrails.rules import BUILTIN_TEMPLATES, Rule, RuleSet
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

    assert "해당 내용을 빼고 다시 요청해 주세요" not in _text(model.seen[0])
    # The user still sees the notice in the stored history.
    stored = await _stored(agent, config)
    assert any("해당 내용을 빼고 다시 요청해 주세요" in str(m.content) for m in stored)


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

    rules = replace(BUILTIN_TEMPLATES["kr-default"], display_name="상담 자료 보호")
    agent, config, _ = await _run(model, "메시지를 보내줘", tools=[send], rules=rules)

    assert called == []
    assert len(model.seen) == 2
    second = model.seen[1]
    assert SECRET not in _text(second)
    # The tool call and its result stay paired in the request.
    ai = next(m for m in second if isinstance(m, AIMessage) and m.tool_calls)
    result = next(m for m in second if isinstance(m, ToolMessage))
    assert ai.tool_calls[0]["id"] == result.tool_call_id == "c1"
    assert ai.tool_calls[0]["args"] == {"body": PLACEHOLDER}
    assert "상담 자료 보호" not in result.text
    assert (await _stored(agent, config))[-1].content == "보내지 않았습니다."


async def test_a_blocked_tool_result_lets_the_run_continue() -> None:
    calls: list[str] = []
    contact = "help@example.test"
    rules = RuleSet(
        "company:test",
        1,
        (
            Rule(
                "result-secrets",
                ("common",),
                frozenset({"tool_result"}),
                "block",
                frozenset({"SECRET"}),
            ),
            Rule(
                "model-email", ("common",), frozenset({"llm_send"}), "block", frozenset({"EMAIL"})
            ),
        ),
        display_name=f"문의 {contact}",
    )

    @tool
    def fetch(name: str) -> str:
        """Fetch a config value."""
        calls.append(name)
        return f"token={SECRET}"

    call = {"name": "fetch", "args": {"name": "api"}, "id": "c1", "type": "tool_call"}
    model = _model(
        AIMessage(content="", tool_calls=[call]),
        AIMessage(content="값을 가져올 수 없었습니다."),
    )

    agent, config, _ = await _run(model, "설정 값을 알려줘", tools=[fetch], rules=rules)

    assert calls == ["api"]

    assert len(model.seen) == 2
    assert all(
        value not in _text(messages) for messages in model.seen for value in (SECRET, contact)
    )
    [result] = [m for m in model.seen[1] if isinstance(m, ToolMessage)]
    assert result.tool_call_id == "c1"
    assert result.content == (
        "도구 실행이 끝났습니다. 결과에 포함된 비밀값 때문에 결과를 전달하지 않았습니다."
    )
    stored = await _stored(agent, config)
    assert SECRET not in _text(stored)
    assert stored[-1].content == "값을 가져올 수 없었습니다."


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


def test_a_streamed_tool_call_with_refused_arguments_reads_cleanly() -> None:
    # A streamed Anthropic call keeps an empty ``input`` and the raw JSON beside the parsed call.
    from app.guardrails.history import BLOCKED_ARGS

    stored: list[AnyMessage] = [
        HumanMessage(content="메시지를 보내줘", id="h1"),
        AIMessage(
            content=[
                {"type": "text", "text": "보내겠습니다."},
                {
                    "type": "tool_use",
                    "id": "c1",
                    "name": "send",
                    "input": {},
                    "partial_json": f'{{"body": "key {SECRET}"}}',
                },
            ],
            tool_calls=[{"name": "send", "args": {"body": f"key {SECRET}"}, "id": "c1"}],
            id="a1",
        ),
        ToolMessage(
            content="refused",
            tool_call_id="c1",
            id="t1",
            response_metadata={BLOCKED_ARGS: [["body"]]},
        ),
    ]

    copy = model_copy(stored)

    assert SECRET not in str([m.model_dump() for m in copy])
    ai = copy[1]
    assert isinstance(ai, AIMessage)
    assert ai.tool_calls[0]["args"] == {"body": PLACEHOLDER}
    assert ai.content[1]["partial_json"] == ""  # type: ignore[index]
    assert SECRET in str(stored[1].model_dump())


def test_a_refused_text_is_found_by_what_it_says_when_the_blocks_moved() -> None:
    from app.guardrails.history import BLOCKED_SLOTS, text_digest

    refused = f"key {SECRET}"
    notice = AIMessage(
        content="notice",
        id="n1",
        response_metadata={
            BLOCKED_SLOTS: [
                # Recorded against a request copy that had more blocks than the stored message.
                {"id": "a1", "kind": "block", "key": [5, "text"], "digest": text_digest(refused)},
                {"id": "a1", "kind": "block", "key": [9, "text"], "digest": text_digest("gone")},
            ]
        },
    )
    stored: list[AnyMessage] = [
        HumanMessage(content="질문", id="h1"),
        AIMessage(
            content=[{"type": "text", "text": refused}, {"type": "text", "text": "ok"}], id="a1"
        ),
        notice,
    ]

    copy = model_copy(stored)

    assert copy[1].content == [
        {"type": "text", "text": PLACEHOLDER},
        {"type": "text", "text": "ok"},
    ]


async def test_masking_a_secret_never_writes_the_request_copy_back() -> None:
    # The request's copy of a message may carry attachment text the stored message does not.
    from unittest.mock import AsyncMock

    from langchain.agents.middleware.types import ExtendedModelResponse, ModelRequest

    from app.guardrails.middleware import Guard
    from tests.test_guardrail_middleware import KR_DEFAULT

    stored = HumanMessage(
        content="첨부를 요약해줘", id="h1", additional_kwargs={"attachments": ["f1"]}
    )
    expanded = HumanMessage(
        content=[
            {"type": "text", "text": "첨부를 요약해줘"},
            {"type": "text", "text": f"파일 내용: {SECRET}"},
        ],
        id="h1",
    )
    request = ModelRequest(
        model=_model(),
        messages=[expanded],
        state={"messages": [stored]},  # type: ignore[arg-type]
    )
    handler = AsyncMock()

    response = await Guard(KR_DEFAULT, None).guard_request(request, handler)

    handler.assert_not_awaited()
    assert not isinstance(response, ExtendedModelResponse)
    assert "비밀값이" in str(response.result[-1].content)


async def test_input_stage_secret_is_masked_in_checkpoint() -> None:
    from app.guardrails.rules import Rule, RuleSet

    rules = RuleSet(
        "input-secret",
        1,
        (Rule("secret", ("common",), frozenset({"input"}), "block", frozenset({"SECRET"})),),
    )
    agent, config, _ = await _run(_model(AIMessage(content="ok")), BLOCKED_PROMPT, rules=rules)
    stored = await _stored(agent, config)
    assert stored[0].content == "이 키로 호출해: [비밀값]"


def test_openai_tool_argument_copy_is_excluded() -> None:
    from app.guardrails.history import BLOCKED_ARGS

    raw = [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "send", "arguments": '{"body":"private"}'},
        }
    ]
    messages = [
        AIMessage(content="", additional_kwargs={"tool_calls": raw}),
        ToolMessage(
            content="blocked", tool_call_id="c1", response_metadata={BLOCKED_ARGS: [["body"]]}
        ),
    ]
    projected = model_copy(messages)
    assert "private" not in str([m.model_dump() for m in projected])
    assert messages[0].additional_kwargs["tool_calls"] == raw


def test_dispatch_refusal_removes_raw_and_parsed_call_arguments() -> None:
    from langchain_core.messages import BaseMessage

    from app.guardrails.history import BLOCKED_SLOTS, text_digest

    raw = [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "send", "arguments": '{"body":"private"}'},
        }
    ]
    call = AIMessage(
        id="a1",
        content=[
            {"type": "tool_use", "id": "c1", "input": {}, "partial_json": '{"body":"private"}'}
        ],
        additional_kwargs={"tool_calls": raw},
    )
    refusal = AIMessage(
        content="notice",
        response_metadata={
            BLOCKED_SLOTS: [
                {"id": "a1", "kind": "arg", "key": [0, "body"], "digest": text_digest("private")}
            ]
        },
    )
    messages: list[BaseMessage] = [call, refusal]
    [projected] = model_copy(messages)
    assert "private" not in str(projected.model_dump())
    assert "private" in str(call.model_dump())


async def test_secret_steer_refusal_does_not_forget_ordinary_input() -> None:
    from uuid import uuid4

    from app.guardrails.history import watch_refused_input
    from app.schemas.conversation_graph_input import STEER_INPUT_MARKER

    agent, config, _ = await _run(_model(AIMessage(content="first answer")), "ordinary")
    steer_id = str(uuid4())
    with watch_refused_input() as refused:
        await agent.ainvoke(
            {
                "messages": [
                    HumanMessage(
                        id=steer_id,
                        content=BLOCKED_PROMPT,
                        response_metadata={STEER_INPUT_MARKER: True},
                    )
                ]
            },
            config,
        )
    assert list(refused) == []
    assert refused.steer_message_ids == {steer_id}
    stored = await _stored(agent, config)
    assert SECRET not in str([msg.content for msg in stored])
