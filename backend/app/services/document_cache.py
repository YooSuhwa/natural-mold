"""Short-lived, actor-scoped reuse after authorization and digest verification."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.authz.org_context import OrgContext


@dataclass(frozen=True)
class ParseKey:
    actor: OrgContext
    source: str
    digest: str
    suffix: str
    pages: tuple[int, ...]
    worker: str


@dataclass
class Pending:
    task: asyncio.Task[tuple[str, int]]
    waiters: int = 0


class ParseCache:
    """Share work on one event loop. Each waiter still owns its own database lease."""

    def __init__(self) -> None:
        self.pending: dict[ParseKey, Pending] = {}
        self.ready: dict[ParseKey, tuple[str, int]] = {}
        self.expiry: dict[ParseKey, asyncio.TimerHandle] = {}

    def forget(self, key: ParseKey) -> None:
        self.ready.pop(key, None)
        if timer := self.expiry.pop(key, None):
            timer.cancel()

    async def read(
        self, key: ParseKey, parse: Callable[[], Awaitable[tuple[str, int]]]
    ) -> tuple[str, int]:
        if key in self.ready:
            return self.ready[key]
        pending = self.pending.get(key)
        if pending is None:
            pending = Pending(asyncio.ensure_future(parse()))
            self.pending[key] = pending
        pending.waiters += 1
        try:
            result = await asyncio.shield(pending.task)
            if key not in self.ready and not result[1] and len(result[0].encode()) <= 1_048_576:
                if len(self.ready) >= 32:
                    self.forget(next(iter(self.ready)))
                self.ready[key] = result
                self.expiry[key] = asyncio.get_running_loop().call_later(60, self.forget, key)
            return result
        finally:
            pending.waiters -= 1
            if not pending.waiters:
                self.pending.pop(key, None)
                if not pending.task.done():
                    pending.task.cancel()
                await asyncio.gather(pending.task, return_exceptions=True)


cache = ParseCache()
