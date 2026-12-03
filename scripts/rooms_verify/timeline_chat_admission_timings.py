"""Time ordinary chat admission inside a performance replica, without recording request data."""

from __future__ import annotations

import time
from collections.abc import Awaitable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, TypeVar

from app.authz.client import FgaClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from starlette.types import ASGIApp, Message, Receive, Scope, Send

T = TypeVar("T")


@dataclass(slots=True)
class _Admission:
    sql_ns: int = 0
    sql_calls: int = 0
    fga_ns: int = 0
    fga_calls: int = 0
    fga_checks: int = 0
    closed: bool = False


_current: ContextVar[_Admission | None] = ContextVar("timed_normal_chat", default=None)


class ChatAdmissionTimings:
    def __init__(self) -> None:
        self.rows: list[dict[str, int | float]] = []

    def install(self) -> None:
        def before(
            _conn: Any, _cursor: Any, _sql: str, _params: Any, ctx: Any, _many: bool
        ) -> None:
            trace = _current.get()
            if trace is not None and not trace.closed:
                ctx.rooms_test_start_ns = time.monotonic_ns()

        def after(
            _conn: Any, _cursor: Any, _sql: str, _params: Any, ctx: Any, _many: bool
        ) -> None:
            trace = _current.get()
            start = getattr(ctx, "rooms_test_start_ns", None)
            if trace is not None and not trace.closed and start is not None:
                trace.sql_calls += 1
                trace.sql_ns += time.monotonic_ns() - start

        event.listen(Engine, "before_cursor_execute", before)
        event.listen(Engine, "after_cursor_execute", after)
        original = FgaClient._run  # noqa: SLF001 -- measure the actual replica client

        async def timed(client: FgaClient, operation: str, call: Awaitable[T]) -> T:
            trace = _current.get()
            if trace is None or trace.closed:
                return await original(client, operation, call)
            start = time.monotonic_ns()
            try:
                return await original(client, operation, call)
            finally:
                trace.fga_ns += time.monotonic_ns() - start
                trace.fga_calls += 1
                trace.fga_checks += int(operation == "check")

        FgaClient._run = timed  # noqa: SLF001 -- installed only in the disposable replica

    async def observe(
        self, app: ASGIApp, scope: Scope, receive: Receive, send: Send
    ) -> None:
        start = time.monotonic_ns()
        trace = _Admission()
        token = _current.set(trace)

        async def forward(message: Message) -> None:
            if message["type"] == "http.response.start" and not trace.closed:
                trace.closed = True
                self.rows.append(
                    {
                        "status": message["status"],
                        "headers_ms": round((time.monotonic_ns() - start) / 1e6, 3),
                        "sql_calls": trace.sql_calls,
                        "sql_round_trip_ms": round(trace.sql_ns / 1e6, 3),
                        "fga_calls": trace.fga_calls,
                        "single_checks": trace.fga_checks,
                        "fga_round_trip_ms": round(trace.fga_ns / 1e6, 3),
                    }
                )
                del self.rows[:-32]
            await send(message)

        try:
            await app(scope, receive, forward)
        finally:
            _current.reset(token)
