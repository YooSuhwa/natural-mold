"""The only retry rules of a model call. The SDKs send once."""

from __future__ import annotations

from dataclasses import dataclass

from .contracts import Failure, LLMErrorKind

K = LLMErrorKind
LONGEST_WAIT = 30.0
_SENDS = {K.CONNECT: 3, K.SERVER: 3, K.RATE_LIMIT: 3, K.TIMEOUT: 2, K.GATEWAY: 3}
UNUSABLE_ANSWER_RETRIES = 1
SWITCHABLE = frozenset(
    {
        K.CONNECT,
        K.SERVER,
        K.TIMEOUT,
        K.RATE_LIMIT,
        K.QUOTA,
        K.AUTH,
        K.MODEL_GONE,
        K.CONTEXT,
        K.BAD_REQUEST,
    }
)


def can_switch_route(failure: Failure) -> bool:
    return failure.kind in SWITCHABLE and not (
        failure.kind is K.BAD_REQUEST and failure.status is None
    )


@dataclass(frozen=True, slots=True)
class Limits:
    per_route: int = 3
    total: int = 5
    first_delay: float = 1.0


def wait_before_retry(
    failure: Failure, *, route_sends: int, total_sends: int, limits: Limits
) -> float | None:
    """Seconds to wait before the same route is asked again, or None to stop asking it."""
    allowed = min(_SENDS.get(failure.kind, 1), limits.per_route)
    if route_sends >= allowed or total_sends >= limits.total:
        return None
    wait = limits.first_delay * 2 ** (route_sends - 1)
    if failure.retry_after is not None:
        wait = max(wait, failure.retry_after)
    return wait if wait <= LONGEST_WAIT else None
