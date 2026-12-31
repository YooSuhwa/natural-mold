"""A provider's policy refusal is not resent, ends in a notice, and stays out of later turns.

The default reliability chain is built as in production and run through a real agent with
scripted fake models that record what they were sent.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver

from app.agent_runtime.lease_middleware_policy import unsupported_middleware
from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.memory_context import MEMORY_USE_RULES
from app.agent_runtime.runtime.model_refusal import (
    MODEL_REFUSAL,
    ProviderRefusalMiddleware,
    Refusal,
    RefusalNoticeMiddleware,
    RefusalRetry,
    classify_refusal,
    refusal_in_message,
)
from app.agent_runtime.runtime.models import _is_retryable_model_error
from app.agent_runtime.runtime.reliability import _build_default_reliability_middleware
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.temporal import build_temporal_context_prompt
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.guardrails.history import BLOCKED_SLOTS, REFUSED_INPUT_TEXT, watch_refused_input
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import LLMErrorKind, NullLedger, Route
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.middleware import RouteFallbackMiddleware
from app.services.ag_ui_start_input import start_message_id
from tests.llm_gateway.fakes import ANSWERS, SPEC, Notes, Provider
from tests.llm_gateway.fakes import model as gateway_model

REQUEST = "정책에 걸리는 요청"


class ScriptedModel(FakeMessagesListChatModel):
    """Plays ``script`` in order (a message is answered, an exception is raised)."""

    script: list[Any] = []
    seen: list[list[BaseMessage]] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
        return self

    async def _agenerate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        async def send() -> ChatResult:
            return self._generate(messages, *args, **kwargs)

        provider = (self.metadata or {})["moldy_model_provider"]
        route = Route(provider, "scripted", "")
        guard = GatewayGuard.of(SPEC, route, NullLedger(), limits=Limits(per_route=1))
        return await guard.send(send)

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.seen.append(list(messages))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return ChatResult(generations=[ChatGeneration(message=item)])


def _model(provider: str, *script: Any) -> ScriptedModel:
    return ScriptedModel(
        responses=[], script=list(script), seen=[], metadata={"moldy_model_provider": provider}
    )


def _refused() -> ModelRefusalError:
    return ModelRefusalError("Model refused to produce the requested output")


def _text(messages: list[BaseMessage]) -> str:
    return "\n".join(str(m.content) for m in messages)


async def _ask(
    models: Sequence[BaseChatModel], prompt: str = REQUEST, *, retry: RefusalRetry | None = None
) -> tuple[Any, RunnableConfig]:
    chain = _build_default_reliability_middleware(list(models), configured_types={"model_retry"})
    for item in chain:
        if isinstance(item, RouteFallbackMiddleware) and retry is not None:
            item.retry = retry
            item.single_send_model = lambda candidate: candidate
    agent = create_agent(models[0], tools=[], middleware=chain, checkpointer=MemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": str(uuid.uuid4())}}
    await agent.ainvoke(
        {"messages": [{"type": "human", "content": prompt}]}, config, durability="sync"
    )
    return agent, config


async def _last(agent: Any, config: RunnableConfig) -> AIMessage:
    return (await agent.aget_state(config)).values["messages"][-1]


def test_an_explicit_refusal_is_recognized() -> None:
    assert classify_refusal(_refused()) == Refusal(
        "refusal", explanation="Model refused to produce the requested output"
    )


def test_a_refusal_is_recognized_through_a_wrapping_error() -> None:
    try:
        try:
            raise _refused()
        except ModelRefusalError as inner:
            raise RuntimeError("stream failed") from inner
    except RuntimeError as outer:
        assert classify_refusal(outer) is not None


@pytest.mark.parametrize(
    ("metadata", "category"),
    [
        ({"finish_reason": "content_filter"}, "content_filter"),
        ({"finish_reason": "SAFETY"}, "safety"),
        ({"finish_reason": "PROHIBITED_CONTENT"}, "prohibited_content"),
        ({"prompt_feedback": {"block_reason": "SAFETY"}}, "safety"),
    ],
)
def test_a_filtered_response_is_recognized(metadata: dict[str, Any], category: str) -> None:
    refusal = refusal_in_message(AIMessage(content="", response_metadata=metadata))

    assert refusal == Refusal("content_filter", category)


@pytest.mark.parametrize(
    "metadata",
    [{"finish_reason": "stop"}, {"finish_reason": "length"}, {"prompt_feedback": {}}, {}],
)
def test_an_ordinary_response_is_not_a_refusal(metadata: dict[str, Any]) -> None:
    assert refusal_in_message(AIMessage(content="답변", response_metadata=metadata)) is None


def test_a_content_filter_request_error_is_recognized() -> None:
    class BadRequest(Exception):
        code = "content_filter"
        body = {"innererror": {"code": "ResponsibleAIPolicyViolation"}}

    assert classify_refusal(BadRequest()) == Refusal(
        "content_filter", "ResponsibleAIPolicyViolation"
    )


def test_other_errors_are_not_refusals() -> None:
    assert classify_refusal(TimeoutError("slow")) is None
    assert classify_refusal(None) is None


def test_a_refusal_is_never_retried() -> None:
    assert _is_retryable_model_error(_refused()) is False


def test_a_refusal_that_fails_a_run_has_its_own_error_code() -> None:
    assert run_error_code(_refused(), "runtime_error") == "model_refused"
    assert run_error_code(TimeoutError("slow"), "runtime_error") == "runtime_error"


async def test_a_refused_request_is_not_sent_to_the_fallback_model() -> None:
    primary = _model("anthropic", _refused())
    fallback = _model("openai", AIMessage(content="대신 답합니다"))

    agent, config = await _ask([primary, fallback])

    assert len(primary.seen) == 1
    assert fallback.seen == []
    notice = await _last(agent, config)
    assert "모델의 안전 정책" in str(notice.content)
    assert notice.response_metadata[MODEL_REFUSAL]["kind"] == "refusal"


async def test_another_failure_still_falls_back() -> None:
    primary = _model("anthropic", TimeoutError("slow"))
    fallback = _model("openai", AIMessage(content="대신 답합니다"))

    agent, config = await _ask([primary, fallback])

    assert (await _last(agent, config)).content == "대신 답합니다"


async def test_a_fallback_that_refuses_stops_the_chain() -> None:
    primary = _model("anthropic", TimeoutError("slow"))
    second = _model("openai", _refused())
    third = _model("google", AIMessage(content="답"))

    agent, config = await _ask([primary, second, third])

    assert third.seen == []
    assert "모델의 안전 정책" in str((await _last(agent, config)).content)


async def test_the_company_may_allow_one_resend_within_the_same_provider() -> None:
    primary = _model("anthropic", _refused())
    other = _model("openai", AIMessage(content="다른 제공사"))
    same = _model("anthropic", AIMessage(content="같은 제공사"))

    agent, config = await _ask([primary, other, same], retry=RefusalRetry("same_provider"))

    assert other.seen == []
    assert len(same.seen) == 1
    assert (await _last(agent, config)).content == "같은 제공사"


async def test_an_allowed_provider_gets_exactly_one_resend() -> None:
    primary = _model("anthropic", _refused())
    first = _model("openai", _refused())
    second = _model("openai", AIMessage(content="답"))

    agent, config = await _ask(
        [primary, first, second],
        retry=RefusalRetry("allowed_providers", frozenset({"openai"})),
    )

    assert len(first.seen) == 1
    assert second.seen == []
    assert "모델의 안전 정책" in str((await _last(agent, config)).content)


@pytest.mark.parametrize(
    ("first", "second", "policy", "destination"),
    [
        (504, "대신 답합니다", RefusalRetry(), "openai"),
        (504, "거절", RefusalRetry(), "openai"),
        ("거절", "같은 제공사", RefusalRetry("same_provider"), "anthropic"),
        ("거절", "거절", RefusalRetry("allowed_providers", frozenset({"openai"})), "openai"),
    ],
)
async def test_real_gateway_distinguishes_timeouts_from_refused_replies(
    first: int | str,
    second: str,
    policy: RefusalRetry,
    destination: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def filtered(provider: str) -> Callable[[str], dict[str, Any]]:
        original = ANSWERS[provider]

        def answer(text: str) -> dict[str, Any]:
            result = original(text)
            if text == "거절":
                if provider == "anthropic":
                    result["stop_reason"] = "refusal"
                else:
                    result["choices"][0]["finish_reason"] = "content_filter"
            return result

        return answer

    for provider in ("anthropic", "openai"):
        monkeypatch.setitem(ANSWERS, provider, filtered(provider))
    wire = Provider(first, second, "허용하지 않은 추가 전송").install(monkeypatch)
    notes = Notes()
    models: list[BaseChatModel] = []
    for provider in ("anthropic", "openai", destination):
        candidate = gateway_model(provider, notes, limits=Limits(per_route=1))
        candidate.metadata = {"moldy_model_provider": provider}
        models.append(candidate)

    agent, config = await _ask(models, retry=policy)
    assert wire.hosts == ["anthropic.example.test", f"{destination}.example.test"]
    started, finished = notes.closed
    expected = LLMErrorKind.TIMEOUT if first == 504 else LLMErrorKind.REFUSAL
    assert started.failure and started.failure.kind == expected
    answer = await _last(agent, config)
    if second == "거절":
        assert finished.failure and finished.failure.kind == LLMErrorKind.REFUSAL
        assert "모델의 안전 정책" in str(answer.content)
    else:
        assert finished.state == "success"
        assert answer.text == second


async def test_a_filtered_response_ends_in_a_notice_without_a_second_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.conversation_gate import runtime_ids

    # The first generated identity overlaps a numeric detector match from a real checkpoint.
    safe_id = uuid.UUID("abfabfab-cdaf-4abe-bcde-efabcdefabcd")
    candidates = iter([uuid.UUID("fafd1879-0906-4d7c-bf5d-bcb413d7ae94"), safe_id])
    monkeypatch.setattr(runtime_ids, "uuid4", candidates.__next__)
    filtered = AIMessage(content="", response_metadata={"finish_reason": "content_filter"})
    primary = _model("openai", filtered)

    agent, config = await _ask([primary])

    assert len(primary.seen) == 1
    notice = await _last(agent, config)
    assert notice.id == str(safe_id)
    assert "분류: content_filter" in str(notice.content)
    assert notice.response_metadata[MODEL_REFUSAL] == {
        "kind": "content_filter",
        "category": "content_filter",
    }


async def test_the_turn_after_a_refusal_does_not_resend_the_refused_request() -> None:
    primary = _model("anthropic", _refused(), AIMessage(content="안녕하세요!"))
    agent, config = await _ask([primary])

    await agent.ainvoke({"messages": [{"type": "human", "content": "안녕"}]}, config)

    sent = primary.seen[1]
    assert REQUEST not in _text(sent)
    assert REFUSED_INPUT_TEXT in _text(sent)
    assert "모델의 안전 정책에 따라 이 요청에는 답변하지 않았습니다" not in _text(sent)
    assert "안녕" in _text(sent)
    assert (await _last(agent, config)).content == "안녕하세요!"
    stored = (await agent.aget_state(config)).values["messages"]
    assert stored[0].content == REQUEST


@pytest.mark.parametrize(
    ("provider", "refused"),
    [
        pytest.param("anthropic", _refused(), id="explicit-refusal"),
        pytest.param(
            "openai",
            AIMessage(content="", response_metadata={"finish_reason": "content_filter"}),
            id="openai-content-filter",
        ),
        pytest.param(
            "google",
            AIMessage(
                content="", response_metadata={"prompt_feedback": {"block_reason": "SAFETY"}}
            ),
            id="gemini-safety",
        ),
    ],
)
@pytest.mark.parametrize("action", ["redact", "block"])
async def test_protected_chat_does_not_resend_a_provider_refusal(
    provider: str, refused: AIMessage | ModelRefusalError, action: Literal["redact", "block"]
) -> None:
    primary = _model(provider, refused, AIMessage(content="안녕하세요!"))
    fallback = _model("openrouter", AIMessage(content="Unexpected fallback"))
    chain = _build_default_reliability_middleware([primary, fallback], configured_types=set())
    policy = GatePolicy(uuid.uuid4(), "enforce", action=action, prohibit_original=True)
    thread = uuid.uuid4()
    saver = ProtectedCheckpointSaver(
        MemorySaver(), policy, thread_id=str(thread), run_id=str(uuid.uuid4())
    )
    temporal_context = build_temporal_context_prompt(now=datetime(2026, 12, 2, 14, tzinfo=UTC))
    prompt = f"Answer plainly.{temporal_context}\n\n{MEMORY_USE_RULES}"
    with chat_model_build(policy):
        agent = build_agent(primary, [], prompt, middleware=chain, checkpointer=saver)
    saver.bind_graph(agent)
    config: RunnableConfig = {"configurable": {"thread_id": str(thread)}}

    async def send(run: str, content: str) -> AIMessage:
        message_id = start_message_id(thread, run, "question", protected=True)
        state = await agent.ainvoke(
            {"messages": [{"role": "user", "id": message_id, "content": content}]},
            config,
            durability="sync",
        )
        return state["messages"][-1]

    notice = await send("first-turn", REQUEST)
    assert len(primary.seen) == 1
    assert not fallback.seen
    assert isinstance(notice.content, str) and "모델의 안전 정책" in notice.content

    answer = await send("next-turn", "안녕")
    assert len(primary.seen) == 2
    assert not fallback.seen
    sent = _text(primary.seen[1])
    assert REQUEST not in sent and notice.content not in sent
    assert REFUSED_INPUT_TEXT in sent and "안녕" in sent
    assert answer.content == "안녕하세요!"


def test_the_notice_wraps_the_chain_and_the_response_check_is_innermost() -> None:
    primary, fallback = _model("anthropic"), _model("openai")

    chain = _build_default_reliability_middleware([primary, fallback], configured_types=set())

    assert isinstance(chain[0], RefusalNoticeMiddleware)
    assert isinstance(chain[1], RouteFallbackMiddleware)
    assert isinstance(chain[-1], ProviderRefusalMiddleware)


def test_a_prepared_run_accepts_the_refusal_middleware() -> None:
    assert unsupported_middleware([RefusalNoticeMiddleware(), ProviderRefusalMiddleware()]) is None


async def test_the_run_learns_that_the_provider_refused_its_request() -> None:
    from app.guardrails.history import watch_refused_input

    with watch_refused_input() as refused:
        await _ask([_model("anthropic", _refused())])
    assert refused

    with watch_refused_input() as refused:
        await _ask([_model("anthropic", AIMessage(content="답"))])
    assert not refused


async def test_a_run_with_fallback_models_follows_the_company_policy(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.agent_runtime.agent_stream_runner import execute_agent_stream
    from tests.authz.test_f09_runtime_memo import _cfg
    from tests.conftest import TestSession

    monkeypatch.setattr("app.database.async_session", TestSession)

    async def fake_stream(*_args: object, **_kwargs: object) -> Any:
        yield "done"

    candidates = [_model("anthropic"), _model("openai")]
    builder = "app.agent_runtime.runtime_component_builder"
    with (
        patch("app.agent_runtime.checkpointer.get_checkpointer"),
        patch("app.agent_runtime.agent_stream_runner.stream_agent_response") as stream,
        patch(f"{builder}.build_agent", return_value=MagicMock()) as build,
        patch(f"{builder}.convert_to_langchain_messages", return_value=[]),
        patch(f"{builder}._build_model_candidates", return_value=candidates),
        patch(f"{builder}._DATA_DIR", tmp_path),
        patch(f"{builder}.resolve_runtime_credentials", new_callable=AsyncMock),
        patch(
            "app.agent_runtime.runtime_preparation.load_refusal_retry",
            new=AsyncMock(return_value=RefusalRetry("same_provider")),
        ),
    ):
        stream.return_value = fake_stream()
        async for _ in execute_agent_stream(_cfg(), []):
            pass

    chain = build.call_args[1]["middleware"]
    fallback = next(item for item in chain if isinstance(item, RouteFallbackMiddleware))
    assert list(fallback.fallbacks) == candidates[1:]
    assert fallback.single_send_model is not None
    assert fallback.retry == RefusalRetry("same_provider")


async def test_real_model_candidates_carry_their_provider() -> None:
    from app.agent_runtime.runtime.model_refusal import provider_of
    from app.agent_runtime.runtime.models import _build_model_candidates
    from app.llm_gateway.lifetime import model_lifetime
    from tests.authz.test_f09_runtime_memo import _cfg

    cfg = _cfg()
    cfg.api_key = "sk-test-not-a-real-key"
    cfg.model_fallback_chain = [
        {
            "provider": "anthropic",
            "model_name": "claude-sonnet-4-5",
            "base_url": None,
            "api_key": "sk-fallback-test",
        },
        {"provider": "openai", "model_name": "gpt-4o-mini", "base_url": None},
    ]

    async with model_lifetime():
        candidates = _build_model_candidates(cfg)

    assert [provider_of(model) for model in candidates] == ["openai", "anthropic", "openai"]


async def test_a_configured_retry_neither_resends_nor_rewords_a_refusal() -> None:
    from app.agent_runtime.middleware_registry import build_middleware_instances

    primary = _model("openai", _refused())
    chain = [
        *_build_default_reliability_middleware([primary], configured_types={"model_retry"}),
        *build_middleware_instances([{"type": "model_retry", "params": {"max_retries": 2}}]),
    ]
    agent = create_agent(primary, tools=[], middleware=chain, checkpointer=MemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": str(uuid.uuid4())}}

    await agent.ainvoke({"messages": [{"type": "human", "content": REQUEST}]}, config)

    assert len(primary.seen) == 1
    notice = await _last(agent, config)
    assert "모델의 안전 정책" in str(notice.content)
    assert MODEL_REFUSAL in notice.response_metadata


async def test_a_configured_retry_still_retries_other_failures() -> None:
    from app.agent_runtime.middleware_registry import build_middleware_instances

    primary = _model("openai", TimeoutError("slow"), AIMessage(content="답"))
    [retry] = build_middleware_instances([{"type": "model_retry", "params": {"max_retries": 2}}])
    retry.initial_delay = 0.0
    agent = create_agent(primary, tools=[], middleware=[retry], checkpointer=MemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": str(uuid.uuid4())}}

    await agent.ainvoke({"messages": [{"type": "human", "content": "질문"}]}, config)

    assert len(primary.seen) == 2
    assert (await _last(agent, config)).content == "답"


async def test_a_refusal_after_a_tool_result_leaves_the_whole_turn_out() -> None:
    from langchain_core.tools import tool

    from app.guardrails.history import PLACEHOLDER

    @tool
    def fetch(name: str) -> str:
        """Fetch a document."""
        return "provider-refused document body"

    call = {"name": "fetch", "args": {"name": "doc"}, "id": "c1", "type": "tool_call"}
    primary = _model(
        "anthropic",
        AIMessage(content="", tool_calls=[call]),
        _refused(),
        AIMessage(content="안녕하세요!"),
    )
    chain = _build_default_reliability_middleware([primary], configured_types={"model_retry"})
    agent = create_agent(primary, tools=[fetch], middleware=chain, checkpointer=MemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": str(uuid.uuid4())}}

    with watch_refused_input() as refused:
        await agent.ainvoke({"messages": [{"type": "human", "content": REQUEST}]}, config)
    assert not refused

    await agent.ainvoke({"messages": [{"type": "human", "content": "안녕"}]}, config)

    sent = primary.seen[2]
    assert REQUEST not in _text(sent)
    assert "provider-refused document body" not in _text(sent)
    ai = next(m for m in sent if isinstance(m, AIMessage) and m.tool_calls)
    result = next(m for m in sent if isinstance(m, ToolMessage))
    assert ai.tool_calls[0]["id"] == result.tool_call_id == "c1"
    assert ai.tool_calls[0]["args"] == {"name": PLACEHOLDER}
    assert result.content == PLACEHOLDER


async def test_a_refusal_after_the_question_was_summarized_leaves_the_tool_result_out() -> None:
    call = {"name": "fetch", "args": {}, "id": "c1", "type": "tool_call"}
    summary = HumanMessage(
        "여기까지의 요약", id="summary", additional_kwargs={"lc_source": "summarization"}
    )
    turn = [
        AIMessage("", id="calls", tool_calls=[call]),
        ToolMessage("문서 내용", tool_call_id="c1", id="result"),
    ]
    request = ModelRequest(
        model=_model("anthropic"),
        messages=[summary, *turn],
        state={"messages": [HumanMessage(REQUEST, id="question"), *turn]},
    )

    async def refuse(_: ModelRequest) -> ModelResponse:
        raise _refused()

    with watch_refused_input() as refused:
        response = await RefusalNoticeMiddleware().awrap_model_call(request, refuse)
    assert not refused
    slots = response.result[0].response_metadata[BLOCKED_SLOTS]
    assert "result" in {slot["id"] for slot in slots}


def test_a_gemini_block_reason_is_read_by_its_name() -> None:
    from enum import Enum

    class BlockedReason(Enum):
        BLOCKED_REASON_UNSPECIFIED = 0
        SAFETY = 1

    blocked = AIMessage(
        content="", response_metadata={"prompt_feedback": {"block_reason": BlockedReason.SAFETY}}
    )
    unspecified = AIMessage(
        content="답",
        response_metadata={
            "prompt_feedback": {"block_reason": BlockedReason.BLOCKED_REASON_UNSPECIFIED}
        },
    )

    assert refusal_in_message(blocked) == Refusal("content_filter", "safety")
    assert refusal_in_message(unspecified) is None


async def test_same_provider_policy_does_not_cross_custom_endpoints() -> None:
    first = _model("openai_compatible", _refused())
    other = _model("openai_compatible", AIMessage(content="unexpected"))
    object.__setattr__(first, "_moldy_refusal_endpoint", "https://one.test/v1")
    object.__setattr__(other, "_moldy_refusal_endpoint", "https://two.test/v1")
    agent, config = await _ask([first, other], retry=RefusalRetry("same_provider"))
    assert other.seen == []
    assert "모델의 안전 정책" in str((await _last(agent, config)).content)


def test_gateway_policy_denial_is_not_a_transient_500() -> None:
    import httpx2
    import openai

    from app.agent_runtime.runtime.models import _is_retryable_model_error

    def rejected(details: str):
        return openai.InternalServerError(
            "failed",
            response=httpx2.Response(500, request=httpx2.Request("POST", "https://llm.example")),
            body={"code": "500", "message": "Custom code guardrail execution failed: " + details},
        )

    error = rejected("보안 정책 위반: 인증 정보가 포함된 요청은 처리할 수 없습니다.")
    assert classify_refusal(error) == Refusal("content_filter", "gateway_policy")
    assert not _is_retryable_model_error(error)
    assert classify_refusal(rejected("temporary service failure")) is None


@pytest.mark.parametrize("name", ["research_search", "tavily_search", "web_scraper", "web_search"])
def test_stored_signed_search_does_not_reenter_the_model_or_break_tool_pairs(name: str) -> None:
    from langchain_core.messages import HumanMessage, ToolMessage

    from app.guardrails.history import model_copy, viewer_copy

    signed = "https://example.org/x?AWSAccessKeyId=old&Signature=opaque"
    old = ToolMessage(signed, name=name, tool_call_id="src", id="result", artifact={"url": signed})
    public = ToolMessage("https://example.org/?date=2027", name=name, tool_call_id="ok")
    plain = ToolMessage(signed, name="read_file", tool_call_id="raw")
    messages = [HumanMessage("조사"), old, public, plain]
    for project in (model_copy, viewer_copy):
        copied = project(messages)
        assert isinstance(copied[1], ToolMessage)
        assert copied[1].tool_call_id == "src" and copied[1].id == old.id
        assert "opaque" not in str(copied[1])
        assert copied[2] is public and copied[3] is plain
    assert old.content == signed
