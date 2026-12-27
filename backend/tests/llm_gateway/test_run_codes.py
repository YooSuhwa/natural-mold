"""Keep the kinds of the gateway and the error codes of a run in step."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.run_error_codes import run_error_code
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
        (503, K.SERVER, "provider_failed"),
        (httpx.ConnectError, K.CONNECT, "provider_disconnected"),
        (httpx.ReadError, K.CONNECT, "provider_disconnected"),
        (httpx.ReadTimeout, K.TIMEOUT, "provider_timeout"),
        (504, K.TIMEOUT, "provider_timeout"),
        (429, K.RATE_LIMIT, "provider_failed"),
        (QUOTA, K.QUOTA, "provider_failed"),
        (SPENT, K.QUOTA, "provider_budget_exceeded"),
        (401, K.AUTH, "llm_credential_required"),
        (403, K.AUTH, "provider_failed"),
        (404, K.MODEL_GONE, "provider_failed"),
        (LONG, K.CONTEXT, "provider_failed"),
        (WRONG, K.BAD_REQUEST, "provider_failed"),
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
