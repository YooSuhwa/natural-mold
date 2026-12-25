import httpx
import httpx2
import openai
import pytest
from langchain_openai import StreamChunkTimeoutError

from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.stream_error_messages import (
    PublicRunError,
    public_stream_error_message,
    stored_run_error_message,
    stored_trigger_error,
)
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.exceptions import AppError
from app.services.prepared_conversation_start import PreparedStartError

SAFE_MODEL_ERROR = (
    "모델 제공자 요청이 실패했습니다. 모델 설정, 자격증명, 사용량 한도를 확인해주세요."
)
GENERIC_ERROR = "응답 생성 중 오류가 발생했습니다."
MODEL_DISCONNECTED = "모델 서버와의 연결이 끊겼습니다. 잠시 후 다시 시도해 주세요."
MODEL_TIMEOUT = "모델 서버가 제때 응답하지 않았습니다. 잠시 후 다시 시도해 주세요."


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


_REQUEST = httpx.Request("POST", "http://internal.example.test/v1")
_CUT = "peer closed connection without sending complete message body (incomplete chunked read)"


@pytest.mark.parametrize("wrap", [lambda error: error, _chained], ids=["direct", "cause"])
@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.RemoteProtocolError(_CUT), MODEL_DISCONNECTED),
        (httpx2.RemoteProtocolError(_CUT), MODEL_DISCONNECTED),
        (openai.APIConnectionError(request=_REQUEST), MODEL_DISCONNECTED),
        (httpx.ReadTimeout("timed out"), MODEL_TIMEOUT),
        (httpx2.ReadTimeout("timed out"), MODEL_TIMEOUT),
        (openai.APITimeoutError(request=_REQUEST), MODEL_TIMEOUT),
        (StreamChunkTimeoutError(60), MODEL_TIMEOUT),
    ],
    ids=lambda value: (
        type(value).__module__.split(".")[0] + "." + type(value).__name__
        if isinstance(value, Exception)
        else ""
    ),
)
def test_a_cut_or_slow_model_connection_says_what_happened(wrap, error, message) -> None:
    assert public_stream_error_message(wrap(error)) == message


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
