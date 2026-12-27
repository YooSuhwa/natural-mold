"""Accept a gateway's in-stream status only while both SDK endpoints remain approved."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.agent_runtime.lease_bound_model import LeaseSendGuard, stream_client_base_url
from app.agent_runtime.stream_retry_policy import (
    gateway_stream_status,
    verified_stream_origin,
)
from app.chat_gateway_origin import gateway_origin

from .contracts import Failure, LLMErrorKind


@dataclass(frozen=True, slots=True)
class StreamEndpoint:
    provider: str
    pinned: str | None = field(repr=False)
    current: Callable[[], object] | None = field(repr=False)

    def origin(self) -> str | None:
        expected = verified_stream_origin(self.provider, self.pinned)
        if expected and self.current is not None and gateway_origin(self.current()) == expected:
            return expected
        return None


@dataclass(frozen=True, slots=True)
class StreamRetry:
    source: StreamEndpoint
    error: BaseException = field(repr=False)
    failure: Failure

    @classmethod
    def recognize(
        cls, source: StreamEndpoint, origin: str | None, error: BaseException
    ) -> StreamRetry | None:
        status = gateway_stream_status(error)
        if status is None or origin is None or source.origin() != origin:
            return None
        if gateway_origin(getattr(getattr(error, "request", None), "url", None)) != origin:
            return None
        failure = (
            Failure(LLMErrorKind.TIMEOUT, "maybe", status)
            if status == 504
            else Failure(LLMErrorKind.RATE_LIMIT, "no", status)
        )
        error.__dict__["_moldy_stream_failure"] = failure
        return cls(source, error, failure)

    def accepts(self, candidate: object) -> bool:
        guard = getattr(candidate, "_lease_guard", None)
        if not isinstance(guard, LeaseSendGuard):
            return False
        target = StreamEndpoint(
            guard.provider, guard.client_base_url, lambda: stream_client_base_url(candidate)
        )
        return target.origin() is not None

    def verify(self, destination: StreamEndpoint | None) -> None:
        if self.source.origin() is None or destination is None or destination.origin() is None:
            raise self.error
