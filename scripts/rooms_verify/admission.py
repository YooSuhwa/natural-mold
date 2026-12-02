"""Fixed loopback admission envelope for the Rooms baseline's HTTP reader."""

import asyncio
import json
import re
import time
from pathlib import Path

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_STREAM = re.compile(r"/api/conversations/[^/]+/ag-ui/stream")
ACTIVE_LIMIT = 4
CAPACITY = 100
WAIT_SECONDS = 4


class ReaderAdmission:
    """Limits preflight through first frame, without buffering subsequent SSE output."""

    def __init__(self, app: ASGIApp, log: Path) -> None:
        self.app = app
        self.log = log.open("x", encoding="ascii", buffering=1)
        self.slots = asyncio.Semaphore(ACTIVE_LIMIT)
        self.pending = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or not _STREAM.fullmatch(scope["path"])
        ):
            await self.app(scope, receive, send)
            return

        entered = time.monotonic_ns()
        depth = self.pending

        async def reject(reason: str) -> None:
            waited = (time.monotonic_ns() - entered) / 1_000_000
            self.record(depth, waited, reason, 503, "rejected")
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        *self.headers(reason, waited),
                        (b"retry-after", b"1"),
                        (b"content-length", b"0"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b""})

        if depth >= CAPACITY:
            await reject("full")
            return

        self.pending += 1
        acquired = False
        released = False
        waited = 0.0
        status = 0
        try:
            try:
                async with asyncio.timeout(WAIT_SECONDS):
                    await self.slots.acquire()
            except TimeoutError:
                await reject("deadline")
                return
            acquired = True
            waited = (time.monotonic_ns() - entered) / 1_000_000

            def release(outcome: str) -> None:
                nonlocal released
                if not released:
                    self.slots.release()
                    self.pending -= 1
                    released = True
                    self.record(depth, waited, "accepted", status, outcome)

            async def observe(message: Message) -> None:
                nonlocal status
                if message["type"] == "http.response.start":
                    status = message["status"]
                    message = {
                        **message,
                        "headers": [*message.get("headers", ()), *self.headers("accepted", waited)],
                    }
                await send(message)
                if not released and message["type"] == "http.response.body":
                    if status >= 400:
                        release("preflight_error")
                    elif b"data:" in message.get("body", b""):
                        release("first_frame")
                    elif not message.get("more_body", False):
                        release("eof")

            try:
                await self.app(scope, receive, observe)
            finally:
                release("closed_before_frame")
        finally:
            if not acquired:
                self.pending -= 1

    @staticmethod
    def headers(decision: str, waited: float) -> list[tuple[bytes, bytes]]:
        return [
            (b"x-moldy-verify-admission", decision.encode("ascii")),
            (b"x-moldy-verify-admission-wait-ms", f"{waited:.3f}".encode("ascii")),
        ]

    def record(self, depth: int, waited: float, decision: str, status: int, outcome: str) -> None:
        self.log.write(
            json.dumps(
                {
                    "ended_ns": time.monotonic_ns(),
                    "pending_before_arrival": depth,
                    "wait_ms": round(waited, 3),
                    "decision": decision,
                    "status": status,
                    "outcome": outcome,
                    "rejected": int(decision in {"full", "deadline"}),
                }
            )
            + "\n"
        )
