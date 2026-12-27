"""How a failed tool call reaches the model: an error result, never a success.

A tool raises ``ToolCallFailed`` and its ``ainvoke`` answers with ``failed_result``. The error
passes the tool's callbacks on the way, so the chat shows a failed call.

What a failure says about the outcome decides the next step. Nothing happened when the call was
never sent, and an answer from the other side ends it too. A request that was sent and got no
answer may have been processed: the text then says to look before sending it again, and a chat
that keeps receipts stops there (``stop_if_unconfirmed``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final, Literal

import httpx
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.errors import GraphBubbleUp

from app.agent_runtime.write_failure import WriteFailure, WriteFailureText
from app.chat_recovery.review_dispatch import settled_failure
from app.outbound.destination import OutboundBlockedError, OutboundResolveError

MAY_HAVE_RUN: Final = (
    "요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인하고, "
    "확인할 방법이 없으면 사용자에게 물어보세요."
)
ALREADY_RAN: Final = (
    "같은 요청을 다시 보내면 두 번 처리됩니다. 결과가 필요하면 조회해서 확인하세요."
)
_ANSWERED: Final = "moldy_answered"
"""Request extension: the call got an answer. It holds the method of the first request, and a
redirect that httpx follows keeps it."""

_READS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
_NOT_SENT: Final = (
    OutboundBlockedError,
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.UnsupportedProtocol,
    httpx.InvalidURL,
)


class ToolCallFailed(Exception):
    """The call failed; the text is what the model and the chat read."""

    outcome: Literal["refused", "timeout", "unknown", "tool_error"] = "refused"
    may_have_run: bool = False
    response: httpx.Response | None = None
    """The answer with an error status: an audit row keeps the status."""
    write_failure: WriteFailure | None = None

    def __str__(self) -> str:
        return WriteFailureText.from_error(super().__str__(), self.write_failure)


class UnconfirmedWrite(ToolCallFailed):
    def __init__(self, message: str, kind: WriteFailure) -> None:
        super().__init__(message)
        self.write_failure = kind
        self.may_have_run = True


def failed_result(error: ToolCallFailed, call: Any, name: str) -> ToolMessage | str:
    """The error result of a tool call; the text alone for a call outside an agent."""
    call_id = call.get("id") if isinstance(call, dict) else None
    if not isinstance(call_id, str):
        return str(error)
    return settled_failure(ToolMessage(str(error), tool_call_id=call_id, name=name, status="error"))


class NotRunTool(StructuredTool):
    """Stands in for a tool that cannot run now: each call answers why, as a failure."""

    @classmethod
    def saying(cls, name: str, description: str, reason: str) -> StructuredTool:
        async def call(**_arguments: Any) -> str:
            raise ToolCallFailed(reason)

        return cls.from_function(coroutine=call, name=name, description=description)

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        try:
            return await super().ainvoke(input, config=config, **kwargs)
        except ToolCallFailed as error:
            return failed_result(error, input, self.name)


def stop_if_unconfirmed() -> None:
    """End a chat that keeps receipts: whether its write took effect is for a person to see."""
    from app.chat_recovery.fence import current_run_fence
    from app.chat_recovery.receipts import ToolRecoveryBlocked

    if current_run_fence() is not None:
        raise ToolRecoveryBlocked("recovery_effect_unconfirmed")


_writing = ContextVar[bool | None]("tool_http_write", default=None)


async def mark_request(request: httpx.Request) -> None:
    if _writing.get() is False and request.method.upper() not in _READS:
        _writing.set(True)


def interrupted_http_request(error: Exception, detail: str | None = None) -> ToolCallFailed:
    """The cause may contain reviewed values. Only a safe description reaches the caller."""
    timeout = isinstance(error, TimeoutError)
    if _writing.get():
        stop_if_unconfirmed()
        text = f"{detail}. {MAY_HAVE_RUN}" if detail else MAY_HAVE_RUN
        failure = UnconfirmedWrite(text, "timeout" if timeout else "unconfirmed")
        failure.outcome = "unknown"
        return failure
    if timeout:
        failure = ToolCallFailed(detail or "제한 시간 안에 응답이 오지 않았습니다.")
        failure.outcome = "timeout"
    else:
        failure = ToolCallFailed(detail or "도구를 실행하지 못했습니다. 도구 설정을 확인해 주세요.")
        failure.outcome = "tool_error"
    return failure


@contextmanager
def http_request_errors() -> Iterator[None]:
    """Remember an attempted write across redirects, scoped to this tool call."""
    token = _writing.set(False)
    try:
        yield
    except GraphBubbleUp:
        raise
    except (TimeoutError, RuntimeError, ValueError) as error:
        raise interrupted_http_request(error) from None
    finally:
        _writing.reset(token)


async def mark_answered(response: httpx.Response) -> None:
    """Response hook of the tools' HTTP client."""
    response.request.extensions.setdefault(_ANSWERED, response.request.method)


def _progress(error: Exception) -> tuple[str | None, bool]:
    """The method the call began with, when known, and whether anything was answered."""
    try:
        request = error.request if isinstance(error, httpx.HTTPError) else None
    except RuntimeError:
        request = None
    if request is None:
        return None, False
    first = request.extensions.get(_ANSWERED)
    return str(first or request.method), first is not None


def _unsure(status: int, method: str) -> bool:
    """A service that failed on its side, or gave up waiting, may have done part of a write."""
    return (status >= 500 or status == httpx.codes.REQUEST_TIMEOUT) and method not in _READS


def http_answer_failed(name: str, status: int, *, method: str, body: str = "") -> ToolCallFailed:
    """The service answered with an error status."""
    text = f"[Tool Error] {name}: HTTP {status}"
    uncertain = _unsure(status, method.upper())
    if uncertain:
        text += f". {MAY_HAVE_RUN}"
    detail = f"{text}\n{body}" if body else text
    failure = UnconfirmedWrite(detail, "unconfirmed") if uncertain else ToolCallFailed(detail)
    failure.response = httpx.Response(status)
    failure.outcome = "tool_error"
    return failure


def http_call_failed(name: str, error: httpx.HTTPError | httpx.InvalidURL) -> ToolCallFailed:
    """What a failed HTTP call tells the model, without the address or the error's own text.

    Raises ``ToolRecoveryBlocked`` in a chat with receipts for an unanswered write.
    """
    method, answered = _progress(error)
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return http_answer_failed(name, status, method=method or "")
    sent = answered or not isinstance(error, _NOT_SENT)
    if isinstance(error, OutboundResolveError):
        reason = "연결할 주소를 찾지 못했습니다. 도구나 연결에 설정한 주소가 맞는지 확인해 주세요."
    elif isinstance(error, OutboundBlockedError):
        reason = (
            "허용되지 않은 주소여서 요청을 보내지 않았습니다. "
            "도구나 연결에 설정한 주소와 허용된 주소를 확인해 주세요."
        )
    elif not sent:
        reason = "서비스에 연결하지 못해 요청을 보내지 않았습니다."
    elif isinstance(error, httpx.TimeoutException):
        reason = "제한 시간 안에 응답이 오지 않았습니다."
    else:
        reason = "응답을 받기 전에 연결이 끊겼습니다."
    uncertain = sent and (method is None or method.upper() not in _READS)
    if uncertain:
        stop_if_unconfirmed()
        failure = UnconfirmedWrite(
            f"[Tool Error] {name}: {reason} {MAY_HAVE_RUN}",
            "timeout" if isinstance(error, httpx.TimeoutException) else "disconnected",
        )
        failure.outcome = "unknown"
        return failure
    failure = ToolCallFailed(f"[Tool Error] {name}: {reason}")
    if sent and isinstance(error, httpx.TimeoutException):
        failure.outcome = "timeout"
    elif sent:
        failure.outcome = "tool_error"
    return failure


__all__ = [
    "ALREADY_RAN",
    "MAY_HAVE_RUN",
    "NotRunTool",
    "ToolCallFailed",
    "UnconfirmedWrite",
    "failed_result",
    "http_answer_failed",
    "http_call_failed",
    "http_request_errors",
    "interrupted_http_request",
    "mark_answered",
    "mark_request",
    "stop_if_unconfirmed",
]
