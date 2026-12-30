"""Sort every failure of a model call into one kind. Callers never read a provider's exception."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Final

import anthropic
import httpx
import httpx2
import openai
from langchain_core.exceptions import ContextOverflowError, ModelAPIError
from langchain_openai import StreamChunkTimeoutError

from app.agent_runtime.lease_bound_model import LeaseProviderTransportError
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.lease_provider_retry_policy import _status_code
from app.agent_runtime.runtime.model_refusal import classify_refusal
from app.agent_runtime.stream_retry_authority import StreamAttemptDenied
from app.agent_runtime.stream_retry_policy import PartialModelStreamError, room_dispatch_denied
from app.llm_authz.contract import REASON, UNAVAILABLE, UPSTREAM, VERDICT, Refusal

from .attempts import can_switch_route
from .contracts import BudgetExceeded, Failure, LLMErrorKind

K = LLMErrorKind
_UNSENT = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
)
_LATE = (
    openai.APITimeoutError,
    anthropic.APITimeoutError,
    StreamChunkTimeoutError,
    httpx.TimeoutException,
    httpx2.TimeoutException,
    TimeoutError,
)
_BROKEN = (
    openai.APIConnectionError,
    anthropic.APIConnectionError,
    httpx.TransportError,
    httpx2.TransportError,
    ConnectionError,
)
GATEWAY_OUTAGES: Final = frozenset({"gateway_unreachable", UNAVAILABLE})
_UNSENT_REASONS = frozenset(Refusal) - {Refusal.TOKEN_USED} | {UNAVAILABLE}
_QUOTA = ("insufficient_quota", "budget_exceeded", "billing", "credit balance")
_CONTEXT = (
    "context_length",
    "context window",
    "maximum context",
    "prompt is too long",
    "input token count",
)


class AgentGatewayUnavailable(RuntimeError):
    """The worker could not connect to the shared gateway before sending anything."""


class RedactedSendError(Exception):
    """Keep billing and transport status when the caller must discard the source error."""

    def __init__(self, code: str, failure: Failure | None = None) -> None:
        super().__init__(code)
        self.failure = failure


class BodyTooLarge(LeaseProviderTransportError):
    def __init__(self) -> None:
        super().__init__("모델 요청 본문이 64MiB를 넘었습니다.", code="llm_body_too_large")


def _chain(error: BaseException | None) -> Iterator[BaseException]:
    for _ in range(8):
        if error is None:
            return
        yield error
        error = error.__cause__ or error.__context__


def provider_budget_exceeded(error: BaseException) -> bool:
    for item in _chain(error):
        if (
            isinstance(item, openai.APIStatusError)
            and item.status_code in (400, 403, 429)
            and isinstance(item.body, Mapping)
        ):
            detail = item.body.get("error", item.body)
            if isinstance(detail, Mapping) and detail.get("type") == "budget_exceeded":
                return True
    return False


def oversized_body(error: BaseException) -> BodyTooLarge | None:
    """The SDKs wrap local HTTP request-hook failures as connection errors."""
    return next((item for item in _chain(error) if isinstance(item, BodyTooLarge)), None)


def provider_error_text(error: BaseException) -> str:
    """The text of a refusal with its code and type.

    The OpenAI SDK has put only the ``message`` of the body in the text since 3.0.
    """
    text, body = str(error), getattr(error, "body", None)
    if isinstance(body, Mapping):
        body = {key: value for key, value in body.items() if key != "message"}
    return text if not body or str(body) in text else f"{text} {body}"


def _headers(error: BaseException) -> Mapping[str, str]:
    return getattr(getattr(error, "response", None), "headers", None) or {}


def _retry_after(error: BaseException) -> float | None:
    value = _headers(error).get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            return max(0.0, (when - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _gateway_verdict(headers: Mapping[str, str]) -> LLMErrorKind | None:
    """Moldy's own refusal looks like a provider's 403 or 503. Only the header tells them apart."""
    verdict = headers.get(VERDICT)
    if verdict is None:
        return None
    if verdict != "denied":
        return K.GATEWAY
    return K.AUTH if headers.get(REASON) == Refusal.CREDENTIAL else K.DENIED


def unsent_reason(error: BaseException) -> str | None:
    """Why agentgateway stopped a send before any provider saw it, or None if one may have.

    Ask only about sends through agentgateway: a provider reached directly can answer with the
    same headers. A used token may belong to a first send that did leave.
    """
    for item in _chain(error):
        if isinstance(item, AgentGatewayUnavailable):
            return "gateway_unreachable"
        headers = _headers(item)
        if VERDICT in headers and UPSTREAM not in headers:
            reason = headers.get(REASON)
            return reason if reason in _UNSENT_REASONS else None
    return None


def _by_status(status: int, text: str) -> tuple[LLMErrorKind, bool]:
    """The kind, and whether the provider may still have worked on the request."""
    if status in (401, 403):
        return K.AUTH, False
    if status == 402 or (status in (400, 429) and any(word in text for word in _QUOTA)):
        return K.QUOTA, False
    if status == 429:
        return K.RATE_LIMIT, False
    if status in (404, 410):
        return K.MODEL_GONE, False
    if status in (408, 504):
        return K.TIMEOUT, True
    if status in (400, 413, 422):
        return (K.CONTEXT if any(word in text for word in _CONTEXT) else K.BAD_REQUEST), False
    if status == 409 or status >= 500:
        return K.SERVER, False
    return K.BAD_REQUEST, False


def classify(error: BaseException) -> Failure:
    chain = list(_chain(error))
    for item in chain:
        if isinstance(item, (asyncio.CancelledError, GeneratorExit)):
            return Failure(K.CANCELLED, "maybe")
        if isinstance(item, AgentGatewayUnavailable):
            return Failure(K.GATEWAY)
        if isinstance(item, RedactedSendError) and item.failure is not None:
            return item.failure
        if isinstance(item, BudgetExceeded):
            return Failure(K.BUDGET)
        if isinstance(
            item, (DispatchDeniedError, LeaseProviderTransportError, StreamAttemptDenied)
        ) or (isinstance(item, Exception) and room_dispatch_denied(item)):
            return Failure(K.DENIED)
        if isinstance(item, PartialModelStreamError):
            return Failure(K.PARTIAL, "maybe")
    if classify_refusal(error) is not None:
        return Failure(K.REFUSAL)
    if any(
        isinstance(item, openai.APIError)
        and not isinstance(item, (openai.APIStatusError, openai.APIConnectionError))
        for item in chain
    ):
        return Failure(K.BAD_REQUEST, "maybe")
    for item in chain:
        status = _status_code(item)
        if status is not None and 400 <= status < 600:
            refused = _gateway_verdict(_headers(item))
            if refused is not None:
                return Failure(refused, "no", status)
            kind, worked = _by_status(status, provider_error_text(item).lower())
            request_id = getattr(item, "request_id", None) or _headers(item).get("x-request-id")
            return Failure(
                kind, "maybe" if worked else "no", status, _retry_after(item), request_id
            )
    if any(isinstance(item, ContextOverflowError) for item in chain):
        return Failure(K.CONTEXT)
    if any(isinstance(item, _UNSENT) for item in chain):
        return Failure(K.CONNECT)
    if any(isinstance(item, _LATE) for item in chain):
        return Failure(K.TIMEOUT, "maybe")
    if any(isinstance(item, _BROKEN) for item in chain):
        return Failure(K.CONNECT, "maybe")
    if any(isinstance(item, (anthropic.APIError, ModelAPIError)) for item in chain):
        return Failure(K.SERVER, "maybe")
    return Failure(K.BAD_REQUEST)


def can_fallback_on_setup(exc: BaseException) -> bool:
    """A setup failure has no input window to compare with a larger candidate."""
    failure = classify(exc)
    return failure.kind is not K.CONTEXT and can_switch_route(failure)
