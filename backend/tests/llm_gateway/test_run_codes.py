"""Keep the kinds of the gateway and the error codes of a run in step."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from ag_ui.core import RunErrorEvent

from app.agent_runtime.ag_ui_v1_outcomes import PendingInterrupts, run_terminal_event
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.run_error_codes import (
    model_login_required,
    protected_stream_error,
    run_error_code,
)
from app.agent_runtime.stream_error_messages import public_stream_error_message
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.llm_gateway.contracts import BudgetExceeded, LLMErrorKind
from app.llm_gateway.errors import classify
from tests.llm_gateway.fakes import Provider, model
from tests.llm_gateway.test_attempts import LONG, QUOTA, WRONG

K = LLMErrorKind
SPENT = (400, {"message": "Budget has been exceeded", "type": "budget_exceeded"})


@pytest.mark.parametrize(
    ("answer", "kind", "code"),
    [
        (503, K.SERVER, "provider_temporarily_unavailable"),
        (httpx.ConnectError, K.CONNECT, "provider_disconnected"),
        (httpx.ReadError, K.CONNECT, "provider_disconnected"),
        (httpx.ReadTimeout, K.TIMEOUT, "provider_timeout"),
        (504, K.TIMEOUT, "provider_timeout"),
        (429, K.RATE_LIMIT, "provider_rate_limited"),
        (QUOTA, K.QUOTA, "provider_insufficient_balance"),
        (SPENT, K.QUOTA, "provider_budget_exceeded"),
        (401, K.AUTH, "llm_credential_required"),
        (403, K.AUTH, "provider_access_denied"),
        (404, K.MODEL_GONE, "provider_model_retired"),
        (LONG, K.CONTEXT, "provider_context_exceeded"),
        (WRONG, K.BAD_REQUEST, "provider_invalid_request"),
    ],
)
async def test_a_provider_failure_keeps_its_run_code(
    answer: Any, kind: LLMErrorKind, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(answer).install(monkeypatch)
    with pytest.raises(Exception) as caught:  # noqa: B017, PT011 - each SDK raises its own
        await model("openai").ainvoke("hi")
    assert classify(caught.value).kind is kind
    assert run_error_code(caught.value, "stream_error") == code


@pytest.mark.parametrize(
    ("error", "kind", "code"),
    [
        (PartialModelStreamError(), K.PARTIAL, PartialModelStreamError.code),
        (DispatchDeniedError("forbidden"), K.DENIED, "forbidden"),
        (BudgetExceeded("tenant"), K.BUDGET, "quota_exceeded"),
    ],
)
def test_a_stop_of_our_own_keeps_its_run_code(
    error: Exception, kind: LLMErrorKind, code: str
) -> None:
    assert classify(error).kind is kind
    assert run_error_code(error, "stream_error") == code


@pytest.mark.parametrize(
    ("answer", "headers", "attempts", "code", "ko", "en"),
    [
        (
            503,
            {},
            3,
            "provider_temporarily_unavailable",
            "일시적인 장애",
            "temporarily unavailable",
        ),
        (
            429,
            {"retry-after": "31"},
            1,
            "provider_rate_limited",
            "잠시 뒤 다시 시도",
            "try again later",
        ),
        (429, {}, 3, "provider_rate_limited", "요청이 너무 많", "too many requests"),
        (
            503,
            {"x-moldy-authz": "unavailable"},
            3,
            "provider_temporarily_unavailable",
            "잠시 뒤 다시 시도",
            "try again later",
        ),
        (
            403,
            {"x-moldy-authz": "denied", "x-moldy-authz-reason": "credential_unavailable"},
            1,
            "llm_credential_required",
            "다시 연결",
            "Reconnect",
        ),
        (
            403,
            {"x-moldy-authz": "denied", "x-moldy-authz-reason": "model_not_allowed"},
            1,
            "provider_access_denied",
            "권한",
            "permission",
        ),
        (401, {}, 1, "llm_credential_required", "다시 연결", "Reconnect"),
        (403, {}, 1, "provider_access_denied", "권한", "permission"),
        (WRONG, {}, 1, "provider_invalid_request", "요청 형식", "request format"),
        (QUOTA, {}, 1, "provider_insufficient_balance", "잔액이 부족", "insufficient credit"),
        (LONG, {}, 1, "provider_context_exceeded", "요청을 나누", "context window"),
        (SPENT, {}, 1, "provider_budget_exceeded", "사용 한도", "budget is exhausted"),
        (504, {}, 2, "provider_timeout", "제때 응답", "timed out"),
    ],
)
async def test_terminal_message_matches_the_failure_without_provider_secrets(
    answer: Any,
    headers: dict[str, str],
    attempts: int,
    code: str,
    ko: str,
    en: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Provider(answer, headers=headers).install(monkeypatch)
    with pytest.raises(Exception) as caught:  # noqa: B017, PT011 - SDK exception varies by status
        await model().ainvoke("secret-input")
    assert len(wire.sent) == attempts
    error = caught.value
    assert run_error_code(error, "stream_error") == code
    assert model_login_required(error) == (code == "llm_credential_required")
    safe = protected_stream_error(error)
    assert run_error_code(safe, "stream_error") == code
    for failure in [error, safe]:
        message = public_stream_error_message(failure)
        assert ko in message
        assert "secret-input" not in message and "openai.example" not in message
    event = run_terminal_event("t", "r", "failed", PendingInterrupts(), error_code=code)
    assert isinstance(event, RunErrorEvent) and event.code == code
    assert en.lower() in event.message.lower()
