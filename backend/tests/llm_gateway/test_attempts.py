"""Count what leaves the process: one retry owner, one budget, nothing sent twice after output."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import httpx
import openai
import pytest
from langchain.agents import create_agent
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.model_refusal import RefusalRetry
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.llm_gateway.attempts import LONGEST_WAIT
from app.llm_gateway.contracts import BudgetExceeded, LLMErrorKind
from app.llm_gateway.errors import classify
from app.llm_gateway.middleware import RouteFallbackMiddleware
from tests.llm_gateway.fakes import Cut, Hang, Notes, Provider, frame, model

ASK: Any = {"messages": [("user", "hi")]}
PROVIDERS = ["openai", "anthropic", "google"]
QUOTA = (429, {"message": "You exceeded your current quota", "code": "insufficient_quota"})
LONG = (400, {"message": "maximum context length is 8192", "code": "context_length_exceeded"})
WRONG = (400, {"message": "unknown field", "type": "invalid_request_error"})


@tool
def get_stock(item: str) -> str:
    """Look up the stock of an item."""
    return "37"


class Stock(BaseModel):
    """The stock of an item."""

    count: int


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_busy_provider_is_asked_three_times(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire, notes = Provider(503).install(monkeypatch), Notes()

    with pytest.raises(Exception) as caught:  # noqa: B017, PT011 - each SDK raises its own
        await model(provider, notes).ainvoke("hi")

    assert classify(caught.value).kind is LLMErrorKind.SERVER
    assert len(wire.sent) == 3
    assert [outcome.final for outcome in notes.closed] == [False, False, True]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_an_answer_after_two_busy_replies(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire, notes = Provider(503, 503, "안녕").install(monkeypatch), Notes()

    answer = await model(provider, notes).ainvoke("hi")

    assert answer.text == "안녕"
    assert len(wire.sent) == 3
    usage = notes.closed[-1].usage
    assert usage and (usage.tokens_in, usage.tokens_out) == (10, 4)


async def test_two_routes_share_five_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    wire, notes = Provider(503).install(monkeypatch), Notes()
    middleware: list[Any] = [
        RouteFallbackMiddleware([model("anthropic", notes), model("google", notes)])
    ]
    agent = create_agent(
        model("openai", notes),
        tools=[get_stock],
        checkpointer=InMemorySaver(),
        middleware=middleware,
    )

    with pytest.raises(Exception, match="busy|UNAVAILABLE|unavailable"):
        await agent.ainvoke(
            ASK, config={"configurable": {"thread_id": "gateway"}}, durability="sync"
        )

    assert wire.hosts == ["openai.example.test"] * 3 + ["anthropic.example.test"] * 2
    assert notes.opened == [
        ("openai", 1, 1),
        ("openai", 2, 2),
        ("openai", 3, 3),
        ("anthropic", 1, 4),
        ("anthropic", 2, 5),
    ]
    assert notes.closed[-1].final


@pytest.mark.parametrize(
    ("answer", "sends", "kind"),
    [
        (QUOTA, 1, LLMErrorKind.QUOTA),
        (LONG, 1, LLMErrorKind.CONTEXT),
        (WRONG, 1, LLMErrorKind.BAD_REQUEST),
        (401, 1, LLMErrorKind.AUTH),
        (403, 1, LLMErrorKind.AUTH),
        (404, 1, LLMErrorKind.MODEL_GONE),
        (429, 3, LLMErrorKind.RATE_LIMIT),
        (504, 2, LLMErrorKind.TIMEOUT),
        (500, 3, LLMErrorKind.SERVER),
        (httpx.ConnectError, 3, LLMErrorKind.CONNECT),
        (httpx.ReadTimeout, 2, LLMErrorKind.TIMEOUT),
        (httpx.ReadError, 3, LLMErrorKind.CONNECT),
    ],
)
async def test_the_kind_of_a_failure_decides_how_often_it_is_sent(
    answer: Any, sends: int, kind: LLMErrorKind, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire, notes = Provider(answer).install(monkeypatch), Notes()

    with pytest.raises(openai.OpenAIError):
        await model("openai", notes).ainvoke("hi")

    assert len(wire.sent) == sends
    failure = notes.closed[-1].failure
    assert failure and failure.kind is kind


async def test_a_long_wait_goes_to_the_next_route(monkeypatch: pytest.MonkeyPatch) -> None:
    wait = {"retry-after": str(LONGEST_WAIT + 1)}
    wire = Provider(429, "넘겨받았습니다", headers=wait).install(monkeypatch)
    middleware: list[Any] = [RouteFallbackMiddleware([model("anthropic")])]
    agent = create_agent(model("openai"), checkpointer=InMemorySaver(), middleware=middleware)

    state = await agent.ainvoke(
        ASK, config={"configurable": {"thread_id": "gateway"}}, durability="sync"
    )

    assert state["messages"][-1].text == "넘겨받았습니다"
    assert wire.hosts == ["openai.example.test", "anthropic.example.test"]


async def test_nothing_is_sent_again_after_output(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Provider([frame(""), frame("재고는 "), frame("37"), Cut]).install(monkeypatch)
    notes, pieces = Notes(), []
    middleware: list[Any] = [RouteFallbackMiddleware([model("anthropic", notes)])]
    agent = create_agent(
        model("openai", notes), checkpointer=InMemorySaver(), middleware=middleware
    )

    async def read() -> None:
        async for piece, _ in agent.astream(
            ASK,
            config={"configurable": {"thread_id": "gateway"}},
            stream_mode="messages",
            durability="sync",
        ):
            pieces.append(cast(Any, piece).text)

    with pytest.raises(PartialModelStreamError) as caught:
        await read()

    assert "".join(pieces) == "재고는 37"
    assert len(wire.sent) == 1
    [outcome] = notes.closed
    assert outcome.estimated and outcome.usage and outcome.usage.tokens_out > 0
    assert run_error_code(caught.value, "stream_error") == PartialModelStreamError.code


async def test_a_stream_that_breaks_before_output_is_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Provider([frame(""), Cut], [frame(""), frame("37개"), "[DONE]"]).install(monkeypatch)

    pieces = [piece.text async for piece in model("openai").astream("hi")]

    assert "".join(pieces) == "37개"
    assert len(wire.sent) == 2


async def test_a_cancelled_stream_reports_what_was_written(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Provider([frame("재고는 37개"), Hang]).install(monkeypatch)
    notes = Notes()

    async def read() -> None:
        async for _ in model("openai", notes).astream("창고 재고 알려줘"):
            pass

    task = asyncio.create_task(read())
    await wire.reached.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    [outcome] = notes.closed
    assert outcome.state == "cancelled" and outcome.estimated and outcome.final
    assert outcome.usage and outcome.usage.tokens_in > 0 and outcome.usage.tokens_out > 0


async def test_a_reader_that_leaves_early_reports_it_too(monkeypatch: pytest.MonkeyPatch) -> None:
    Provider([frame("하나"), frame("둘"), "[DONE]"]).install(monkeypatch)
    notes = Notes()

    stream = model("openai", notes).astream("hi")
    await anext(stream)
    await stream.aclose()
    async with asyncio.timeout(30):
        await notes.finished.wait()

    assert [outcome.state for outcome in notes.closed] == ["cancelled"]


async def test_permission_is_asked_before_every_send(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    wire, notes, asked = Provider(503).install(monkeypatch), Notes(), []

    @asynccontextmanager
    async def permit(*_: Any, **__: Any):
        asked.append(1)
        if len(asked) > 1:
            raise DispatchDeniedError("organization_archived")
        yield None

    middleware: list[Any] = [RouteFallbackMiddleware([model("anthropic", notes)])]
    first = model("openai", notes, permit_opener=permit)
    with pytest.raises(DispatchDeniedError):
        await create_agent(first, checkpointer=InMemorySaver(), middleware=middleware).ainvoke(
            ASK, config={"configurable": {"thread_id": "gateway"}}, durability="sync"
        )

    assert wire.hosts == ["openai.example.test"]
    assert [failure.kind for failure in notes.abandoned] == [LLMErrorKind.DENIED]


async def test_a_used_up_limit_is_not_tried_on_another_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Spent(Notes):
        async def open(self, call: Any) -> Any:
            raise BudgetExceeded("tenant")

    wire = Provider("답").install(monkeypatch)
    middleware: list[Any] = [RouteFallbackMiddleware([model("anthropic")])]
    agent = create_agent(
        model("openai", Spent()), checkpointer=InMemorySaver(), middleware=middleware
    )
    with pytest.raises(BudgetExceeded):
        await agent.ainvoke(
            ASK, config={"configurable": {"thread_id": "gateway"}}, durability="sync"
        )
    assert wire.sent == []


async def test_a_question_too_long_goes_only_to_a_longer_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Provider(LONG, "읽었습니다").install(monkeypatch)
    small = {"context_window": 8_000}
    middleware: list[Any] = [
        RouteFallbackMiddleware(
            [model("google", params=small), model("anthropic", params={"context_window": 200_000})]
        )
    ]
    agent = create_agent(
        model("openai", params=small), checkpointer=InMemorySaver(), middleware=middleware
    )

    await agent.ainvoke(ASK, config={"configurable": {"thread_id": "gateway"}}, durability="sync")

    assert wire.hosts == ["openai.example.test", "anthropic.example.test"]


@pytest.mark.parametrize(
    "intervening_error",
    [401, (400, {"code": "content_filter", "message": "filtered"})],
    ids=["auth", "permitted-refusal-resend"],
)
async def test_context_overflow_excludes_short_models_for_this_request_only(
    monkeypatch: pytest.MonkeyPatch, intervening_error: Any
) -> None:
    wire = Provider(LONG, intervening_error, "읽었습니다", 401, 401, "다음 답변").install(
        monkeypatch
    )
    primary = model("openai", params={"context_window": 8_000})
    large = model("openai", params={"context_window": 200_000})
    short = model("google", params={"context_window": 8_000})
    medium = model("anthropic", params={"context_window": 16_000})
    large.metadata = {"moldy_model_provider": "openai"}
    short.metadata = {"moldy_model_provider": "google"}
    medium.metadata = {"moldy_model_provider": "anthropic"}
    fallback = RouteFallbackMiddleware([large, short, medium])
    fallback.retry = RefusalRetry("allowed_providers", frozenset({"google", "anthropic"}))
    fallback.single_send_model = lambda candidate: candidate
    agent = create_agent(primary, checkpointer=InMemorySaver(), middleware=[fallback])

    first = await agent.ainvoke(
        ASK, config={"configurable": {"thread_id": "long"}}, durability="sync"
    )
    assert first["messages"][-1].text == "읽었습니다"
    assert "google.example.test" not in wire.hosts
    assert wire.hosts[-1] == "anthropic.example.test"

    second = await agent.ainvoke(
        ASK, config={"configurable": {"thread_id": "short"}}, durability="sync"
    )
    assert second["messages"][-1].text == "다음 답변"
    assert wire.hosts[-1] == "google.example.test"


async def test_context_overflow_on_a_backup_raises_the_minimum_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    larger_overflow = (
        400,
        {"code": "context_length_exceeded", "message": "maximum context length is 16384"},
    )
    wire = Provider(LONG, larger_overflow, 401, "보내지 않아야 합니다").install(monkeypatch)
    fallback = RouteFallbackMiddleware(
        [
            model("openai", params={"context_window": 16_000}),
            model("openai", params={"context_window": 200_000}),
            model("google", params={"context_window": 12_000}),
        ]
    )
    agent = create_agent(
        model("openai", params={"context_window": 8_000}),
        checkpointer=InMemorySaver(),
        middleware=[fallback],
    )

    with pytest.raises(openai.AuthenticationError):
        await agent.ainvoke(ASK, config={"configurable": {"thread_id": "long"}}, durability="sync")
    assert "google.example.test" not in wire.hosts


async def test_tools_and_structured_output_go_through_the_same_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire, notes = Provider(503, "끝").install(monkeypatch), Notes()
    await model("openai", notes).bind_tools([get_stock]).ainvoke("hi")
    assert [body["tools"][0]["function"]["name"] for _, body, _ in wire.sent] == ["get_stock"] * 2

    wire, structured = Provider(503, '{"count": 37}').install(monkeypatch), Notes()
    asked = model("openai", structured).with_structured_output(Stock, method="json_schema")
    assert await asked.ainvoke("hi") == Stock(count=37)
    assert len(wire.sent) == len(structured.closed) == 2
    assert wire.sent[-1][1]["response_format"]["json_schema"]["name"] == "Stock"


async def test_prompt_cache_marks_stay_and_leave_with_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Provider(503, 503, 503, "끝").install(monkeypatch)
    middleware: list[Any] = [
        RouteFallbackMiddleware([model("openai")]),
        AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore"),
    ]
    agent = create_agent(
        model("anthropic"),
        tools=[get_stock],
        system_prompt="규칙",
        checkpointer=InMemorySaver(),
        middleware=middleware,
    )

    await agent.ainvoke(ASK, config={"configurable": {"thread_id": "gateway"}}, durability="sync")

    anthropic, openai_ = wire.sent[0][1], wire.sent[-1][1]
    assert "cache_control" in str(anthropic)
    assert wire.hosts == ["anthropic.example.test"] * 3 + ["openai.example.test"]
    assert "cache_control" not in str(openai_)
    assert openai_["tools"][0]["type"] == "function"


@pytest.mark.parametrize(
    ("status", "after", "expected_waits", "last_host"),
    [
        (503, None, [1.0, 2.0], "openai.example.test"),
        (429, "7", [7.0, 7.0], "openai.example.test"),
        (429, "30", [30.0, 30.0], "openai.example.test"),
        (429, "30.01", [], "anthropic.example.test"),
        (429, "Thu, 01 Jan 2099 00:00:00 GMT", [], "anthropic.example.test"),
        (429, "Thu, 01 Jan 1970 00:00:00 GMT", [1.0, 2.0], "openai.example.test"),
        (429, "not-a-delay", [1.0, 2.0], "openai.example.test"),
    ],
)
async def test_retry_after_includes_thirty_seconds_but_longer_delays_switch_immediately(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    after: str | None,
    expected_waits: list[float],
    last_host: str,
) -> None:
    from app.llm_gateway.middleware import invoke_with_fallback

    waits: list[float] = []

    async def wait(delay: float) -> None:
        waits.append(delay)

    headers = {"retry-after": after} if after else {}
    script = [status, status, "복구"] if expected_waits else [status, "복구"]
    wire = Provider(*script, headers=headers).install(monkeypatch)

    async def ask(candidate: Any) -> str:
        return (await candidate.ainvoke("재고")).text

    answer = await invoke_with_fallback(
        model("openai", sleep=wait), [model("anthropic", sleep=wait)], ask
    )
    assert answer == "복구"
    assert waits == expected_waits
    assert wire.hosts[0] == "openai.example.test" and wire.hosts[-1] == last_host


@pytest.mark.parametrize(
    ("retry_after", "expected_provider"),
    [("30", "openai"), ("30.01", "anthropic")],
)
async def test_the_provider_can_wait_up_to_thirty_seconds_inclusive(
    retry_after: str, expected_provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Provider(429, "재고 확인", headers={"retry-after": retry_after}).install(monkeypatch)
    delays: list[float] = []

    async def record_delay(delay: float) -> None:
        delays.append(delay)

    primary = model("openai", sleep=record_delay)
    middleware: list[Any] = [RouteFallbackMiddleware([model("anthropic")])]
    agent = create_agent(primary, checkpointer=InMemorySaver(), middleware=middleware)
    state = await agent.ainvoke(
        ASK, config={"configurable": {"thread_id": "retry-limit"}}, durability="sync"
    )
    assert state["messages"][-1].text == "재고 확인"
    assert wire.hosts[-1] == f"{expected_provider}.example.test"
    if expected_provider == "openai":
        assert delays == [30.0]
    else:
        assert not delays
