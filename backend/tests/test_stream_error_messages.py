from collections.abc import AsyncIterator
from typing import Any

import anthropic
import httpx
import httpx2
import openai
import pytest
from ag_ui.core import RunErrorEvent
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langchain_anthropic import StreamChunkTimeoutError as AnthropicStreamTimeout
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import tool
from langchain_openai import StreamChunkTimeoutError
from langchain_openai.chat_models.base import OpenAIResponsesServerError
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.ag_ui_v1_outcomes import PendingInterrupts, run_terminal_event
from app.agent_runtime.mcp_preparation import McpPreparationError
from app.agent_runtime.run_error_codes import (
    CALL_LIMIT_ERRORS,
    protected_stream_error,
    run_error_code,
)
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.stream_error_messages import (
    PublicRunError,
    public_stream_error_message,
    stored_run_error_message,
    stored_trigger_error,
)
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.exceptions import AppError
from app.outbound.destination import OutboundBlockedError, OutboundResolveError
from app.services.prepared_conversation_start import PreparedStartError
from app.services.prepared_trigger_resolver import PreparedTriggerStaleError

SAFE_MODEL_ERROR = (
    "모델 제공자 요청이 실패했습니다. 모델 설정, 자격증명, 사용량 한도를 확인해주세요."
)
GENERIC_ERROR = "응답 생성 중 오류가 발생했습니다."
MODEL_DISCONNECTED = "모델 서버와의 연결이 끊겼습니다. 잠시 후 다시 시도해 주세요."
MODEL_TIMEOUT = "모델 서버가 제때 응답하지 않았습니다. 잠시 후 다시 시도해 주세요."
SERVICE_DISCONNECTED = (
    "외부 서비스와의 연결이 끊겼습니다. 연결 설정을 확인하고 잠시 후 다시 시도해 주세요."
)
SERVICE_TIMEOUT = "외부 서비스가 제때 응답하지 않았습니다. 잠시 후 다시 시도해 주세요."
ADDRESS_BLOCKED = (
    "허용되지 않은 주소여서 요청을 보내지 않았습니다. "
    "도구나 연결에 설정한 주소와 허용된 주소를 확인해 주세요."
)
ADDRESS_UNKNOWN = "연결할 주소를 찾지 못했습니다. 도구나 연결에 설정한 주소가 맞는지 확인해 주세요."
SERVICE_FAILED = (
    "외부 서비스가 요청을 처리하지 못했습니다. "
    "도구 설정과 연결한 계정의 권한을 확인한 뒤 다시 시도해 주세요."
)
CODES = {
    MODEL_DISCONNECTED: "provider_disconnected",
    MODEL_TIMEOUT: "provider_timeout",
    SERVICE_DISCONNECTED: "external_service_disconnected",
    SERVICE_TIMEOUT: "external_service_timeout",
    SERVICE_FAILED: "external_service_failed",
    ADDRESS_BLOCKED: "external_address_blocked",
    ADDRESS_UNKNOWN: "external_address_unknown",
}


def _status_error(http: Any) -> Exception:
    request = http.Request("GET", "http://internal.example.test/v1")
    return http.HTTPStatusError(
        "404 for http://internal.example.test/v1", request=request, response=http.Response(404)
    )


def test_public_stream_error_message_hides_provider_budget_details() -> None:
    message = public_stream_error_message(
        RuntimeError(
            "Error code: 400 - {'error': {'message': 'Budget has been exceeded! "
            "Team=c23c3394-3735-43bd-a00d-e20e1088f536 Current cost: 200.31, "
            "Max budget: 200.0', 'type': 'budget_exceeded'}}"
        )
    )

    assert message == SAFE_MODEL_ERROR
    assert "Team=" not in message
    assert "200.31" not in message


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (AppError("TOOL_FAILED", "도구 실행에 실패했습니다."), "도구 실행에 실패했습니다."),
        (PublicRunError("마지막 저장본은 유지됩니다."), "마지막 저장본은 유지됩니다."),
        (OutputLimitError(), str(OutputLimitError())),
        (PartialModelStreamError(), str(PartialModelStreamError())),
        (PreparedStartError(), "prepared_run_start_failed"),
        (
            PreparedTriggerStaleError("trigger_missing"),
            "prepared_trigger_stale:trigger_missing",
        ),
        (
            AppError("CONNECTION_KEY", "anthropic 연결의 api_key를 확인해 주세요."),
            "anthropic 연결의 api_key를 확인해 주세요.",
        ),
    ],
)
def test_text_written_for_people_and_codes_are_kept(error: Exception, message: str) -> None:
    assert public_stream_error_message(error) == message


@pytest.mark.parametrize(
    "text",
    [
        "upstream internal.example.test refused",
        "서버 http://internal.example.test:8080 응답 없음",
        "[Errno 2] No such file or directory: '/srv/runs/4a89/input.json'",
    ],
)
def test_unknown_exception_text_is_never_public(text: str) -> None:
    assert public_stream_error_message(RuntimeError(text)) == GENERIC_ERROR


def _chained(cause: Exception) -> Exception:
    try:
        raise RuntimeError("stream failed at internal.example.test") from cause
    except RuntimeError as error:
        return error


_REQUEST = httpx2.Request("POST", "http://internal.example.test/v1")
_CUT = "peer closed connection without sending complete message body (incomplete chunked read)"


@pytest.mark.parametrize("wrap", [lambda error: error, _chained], ids=["direct", "cause"])
@pytest.mark.parametrize(
    ("error", "message"),
    [
        (openai.APIConnectionError(request=_REQUEST), MODEL_DISCONNECTED),
        (anthropic.APIConnectionError(request=_REQUEST), MODEL_DISCONNECTED),
        (openai.APITimeoutError(request=_REQUEST), MODEL_TIMEOUT),
        (anthropic.APITimeoutError(request=_REQUEST), MODEL_TIMEOUT),
        (StreamChunkTimeoutError(60), MODEL_TIMEOUT),
        (AnthropicStreamTimeout(60), MODEL_TIMEOUT),
    ],
    ids=lambda value: (
        type(value).__module__.split(".")[0] + "." + type(value).__name__
        if isinstance(value, Exception)
        else ""
    ),
)
def test_a_cut_or_slow_model_connection_says_what_happened(wrap, error, message) -> None:
    assert public_stream_error_message(wrap(error)) == message
    assert run_error_code(wrap(error), "run_failed") == CODES[message]


@pytest.mark.parametrize(
    ("sdk", "stream_cls"),
    [
        (openai.AsyncOpenAI, openai.AsyncStream[object]),
        (anthropic.AsyncAnthropic, anthropic.AsyncStream[object]),
    ],
    ids=["openai", "anthropic"],
)
@pytest.mark.parametrize(
    ("failure", "message"),
    [("RemoteProtocolError", MODEL_DISCONNECTED), ("ReadTimeout", MODEL_TIMEOUT)],
)
async def test_an_answer_cut_while_it_is_read_blames_the_model_server(
    sdk: Any, stream_cls: Any, failure: str, message: str
) -> None:
    class BrokenBody(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b": the answer begins\n\n"
            raise getattr(httpx2, failure)(_CUT)

    def answer(_request: Any) -> Any:
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=BrokenBody()
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as transport:
        client = sdk(api_key="test", base_url="http://model.example.test", http_client=transport)
        with pytest.raises((httpx2.TransportError, openai.APIConnectionError)) as cut:
            async for _ in await client.post(
                "/stream", cast_to=object, stream=True, stream_cls=stream_cls
            ):
                pass

    assert public_stream_error_message(cut.value) == message
    assert run_error_code(cut.value, "run_failed") == CODES[message]


@pytest.mark.parametrize("wrap", [lambda error: error, _chained], ids=["direct", "cause"])
@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ConnectError("tool.example.test down"), SERVICE_DISCONNECTED),
        (httpx2.RemoteProtocolError(_CUT), SERVICE_DISCONNECTED),
        (httpx.ReadTimeout("timed out"), SERVICE_TIMEOUT),
        (httpx2.ReadTimeout("timed out"), SERVICE_TIMEOUT),
        (OutboundBlockedError("host 'tool.example.test' is not allowed"), ADDRESS_BLOCKED),
        (OutboundResolveError("host 'tool.example.test' could not be resolved"), ADDRESS_UNKNOWN),
        (_status_error(httpx), SERVICE_FAILED),
        (_status_error(httpx2), SERVICE_FAILED),
    ],
    ids=lambda value: (
        type(value).__module__.split(".")[0] + "." + type(value).__name__
        if isinstance(value, Exception)
        else ""
    ),
)
def test_a_broken_tool_connection_does_not_blame_the_model(wrap, error, message) -> None:
    assert public_stream_error_message(wrap(error)) == message
    code = run_error_code(wrap(error), "run_failed")
    assert code == CODES[message]
    event = run_terminal_event("t", "r", "failed", PendingInterrupts(), error_code=code)
    assert isinstance(event, RunErrorEvent) and event.code == code
    assert protected_stream_error(error).__dict__["code"] == code


@pytest.mark.parametrize("status", [400, 404, 429, 500, 529])
@pytest.mark.parametrize("sdk", [openai.AsyncOpenAI, anthropic.AsyncAnthropic])
async def test_an_error_answer_of_the_model_server_is_not_an_external_service(
    sdk: Any, status: int
) -> None:
    refuse = httpx2.MockTransport(lambda _request: httpx2.Response(status, json={}))
    async with httpx2.AsyncClient(transport=refuse) as transport:
        client = sdk(
            api_key="test",
            base_url="http://model.example.test",
            http_client=transport,
            max_retries=0,
        )
        with pytest.raises((openai.APIStatusError, anthropic.APIStatusError)) as refused:
            await client.models.list()

    assert public_stream_error_message(refused.value) == SAFE_MODEL_ERROR
    assert run_error_code(refused.value, "run_failed") == "provider_failed"


def test_a_refused_gemini_request_blames_the_model() -> None:
    from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError

    failure = ChatGoogleGenerativeAIError("Error calling model 'gemini' (RESOURCE_EXHAUSTED)")
    assert public_stream_error_message(failure) == SAFE_MODEL_ERROR
    assert run_error_code(failure, "run_failed") == "provider_failed"


def test_a_server_error_in_an_openai_response_stream_blames_the_model() -> None:
    failure = OpenAIResponsesServerError("The server had an error at internal.example.test")
    assert run_error_code(failure, "run_failed") == "provider_temporarily_unavailable"
    assert "모델" in public_stream_error_message(failure)


def test_a_model_address_that_is_not_allowed_is_named_as_the_reason() -> None:
    failure = openai.APIConnectionError(request=_REQUEST)
    failure.__cause__ = OutboundBlockedError("host 'internal.example.test' is not allowed")
    assert public_stream_error_message(failure) == ADDRESS_BLOCKED
    assert run_error_code(failure, "run_failed") == "external_address_blocked"


@pytest.mark.parametrize(
    ("reason", "code"),
    [("timeout", CODES[SERVICE_TIMEOUT]), ("missing_tool", "mcp_preparation_failed")],
)
def test_only_a_silent_mcp_server_is_a_service_that_was_too_slow(reason: str, code: str) -> None:
    error = PreparedStartError()
    error.__cause__ = McpPreparationError(reason)
    assert run_error_code(error, "run_failed") == code


def test_a_timeout_that_names_no_service_keeps_the_code_of_its_step() -> None:
    assert run_error_code(TimeoutError(), "run_failed") == "run_failed"


def test_an_error_raised_while_handling_a_cut_connection_is_not_a_cut_connection() -> None:
    failure = ValueError("cannot parse")
    failure.__context__ = httpx.ReadTimeout("timed out")
    assert public_stream_error_message(failure) == GENERIC_ERROR
    assert run_error_code(failure, "run_failed") == "run_failed"


@tool
def _look_up() -> str:
    """Look something up."""
    return "found"


class _AlwaysCallsTheTool(FakeMessagesListChatModel):
    def bind_tools(self, *_args, **_kwargs):
        return self


@pytest.mark.parametrize(
    ("middleware", "recursion_limit"),
    [
        ([ModelCallLimitMiddleware(run_limit=1, exit_behavior="error")], 50),
        ([ToolCallLimitMiddleware(run_limit=1, exit_behavior="error")], 50),
        ([], 3),
    ],
    ids=["model calls", "tool calls", "steps"],
)
def test_reaching_a_limit_of_the_agent_says_how_to_go_on(middleware, recursion_limit) -> None:
    calls: list[BaseMessage] = [
        AIMessage("", tool_calls=[{"name": "_look_up", "args": {}, "id": f"call-{index}"}])
        for index in range(3)
    ]
    agent = create_agent(
        _AlwaysCallsTheTool(responses=calls),
        [_look_up],
        middleware=middleware,
        checkpointer=InMemorySaver(),
    )

    with pytest.raises(CALL_LIMIT_ERRORS) as stopped:
        agent.invoke(
            {"messages": [HumanMessage("go")]},
            {"recursion_limit": recursion_limit, "configurable": {"thread_id": "limit"}},
            durability="sync",
        )

    message = public_stream_error_message(stopped.value)
    assert "한도를 늘리거나" in message and "잠시 후" not in message
    code = run_error_code(stopped.value, "run_failed")
    assert code == "call_limit_reached"
    event = run_terminal_event("t", "r", "failed", PendingInterrupts(), error_code=code)
    assert isinstance(event, RunErrorEvent) and event.code == code


@pytest.mark.parametrize(
    ("stored", "public"),
    [
        (None, None),
        ("recovery_limit_reached", "recovery_limit_reached"),
        ("실행 권한이 변경되어 작업을 중단했습니다.", "실행 권한이 변경되어 작업을 중단했습니다."),
        (_CUT, GENERIC_ERROR),
        ("Error code: 400 - {'error': {'message': '예산 초과 Team=c23c'}}", GENERIC_ERROR),
    ],
)
def test_chat_runs_saved_with_raw_text_are_read_without_it(stored, public) -> None:
    assert stored_run_error_message(stored) == public


@pytest.mark.parametrize(
    ("stored", "public"),
    [
        (None, None),
        ("llm_credential_required", "llm_credential_required"),
        ("permission_revoked: AGENT_NOT_FOUND", "permission_revoked: AGENT_NOT_FOUND"),
        ("delegation_broken: required link unavailable (tool 1)", "delegation_broken"),
        ("connection_unavailable: http://internal.example.test", "connection_unavailable"),
        ("max_runs reached", "max_runs_reached"),
        ("approval approval_expired", "approval_expired"),
        ("approval arguments_changed", "approval_canceled"),
        ("approval emergency_stop", "agent_emergency_stopped"),
        ("run canceled", "run_canceled"),
        ("team_wait_skipped", "team_wait_skipped"),
        ("run failed", "run_failed"),
        ("upstream internal.example.test refused", "run_failed"),
        ("timeout: internal.example.test", "run_failed"),
    ],
)
def test_schedule_failures_are_read_as_codes(stored, public) -> None:
    assert stored_trigger_error(stored) == public


def test_partial_stream_failure_preserves_public_code_without_gateway_details() -> None:
    failure = PartialModelStreamError()
    failure.__cause__ = RuntimeError("untrusted gateway diagnostic")
    assert run_error_code(failure, "stream_error") == "partial_model_stream"
    assert "gateway" not in public_stream_error_message(failure)
    outer = RuntimeError("provider failed")
    outer.__cause__ = failure
    assert run_error_code(outer, "runtime_error") == "partial_model_stream"
