"""Keep a private-input interrupt before the first attempted external effect."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from langchain_core.messages import ToolMessage


class ReviewedDispatch:
    """Tool implementations that claim their receipt after review, before transport."""


_pending = ContextVar[Callable[[], Awaitable[None]] | None]("review_dispatch", default=None)


@contextmanager
def pending_review(claim: Callable[[], Awaitable[None]] | None) -> Iterator[None]:
    token = _pending.set(claim)
    try:
        yield
    finally:
        _pending.reset(token)


async def before_transport() -> None:
    claim = _pending.get()
    if claim is not None:
        await claim()


_refusals = ContextVar[list[ToolMessage] | None]("dispatch_refusals", default=None)


@contextmanager
def dispatch_refusals() -> Iterator[list[ToolMessage]]:
    refused: list[ToolMessage] = []
    token = _refusals.set(refused)
    try:
        yield refused
    finally:
        _refusals.reset(token)


def settled_failure(result: ToolMessage) -> ToolMessage:
    """An error result whose outcome is known: nothing was sent, or the other side answered.

    The receipt of the call closes with it. Any other error result of a write stops the chat.
    """
    return refused_before_dispatch(result)


def refused_before_dispatch(result: ToolMessage) -> ToolMessage:
    refused = _refusals.get()
    if refused is not None:
        refused.append(result)
    return result
