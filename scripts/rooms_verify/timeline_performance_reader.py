"""Receive real AG-UI posts and acknowledge groups only at an applied Room cursor."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from secrets import randbelow
from typing import Any
from uuid import UUID

import httpx
from timeline_client import frames


@dataclass
class RoomReader:
    actor: Any
    room_id: UUID
    replica: int
    cursor: str
    capture: bool = False
    probe_tag: str | None = None
    statuses: list[int] = field(default_factory=list)
    transcript: list[dict] = field(default_factory=list, repr=False)
    applied: dict[str, tuple[str, int]] = field(default_factory=dict, repr=False)
    opened_ns: int = 0
    closed_ns: int = 0
    fault: str | None = None
    terminal_code: str | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    busy_responses: list[tuple[int, int]] = field(default_factory=list)
    retry_delays: list[float] = field(default_factory=list)

    async def run(self, deadline: float, *, single_offer: bool = False) -> None:
        client = self.actor.client(self.replica)
        url = f"/api/rooms/{self.room_id}/ag-ui"
        headers = {"x-rooms-probe-reader": self.probe_tag} if self.probe_tag else {}
        try:
            while time.monotonic() < deadline:
                async with client.stream(
                    "GET", url, params={"after": self.cursor}, headers=headers, timeout=None
                ) as response:
                    status = response.status_code
                    self.statuses.append(status)
                    if status in (429, 503) and response.headers.get("Retry-After"):
                        wait = int(response.headers["Retry-After"])
                        if not 1 <= wait <= 30:
                            raise ValueError("Invalid Room stream retry delay")
                        await response.aread()
                        if response.json().get("error", {}).get("code") != "ROOM_READ_BUSY":
                            raise ValueError("Unexpected application failure during Room admission")
                        self.busy_responses.append((status, wait))
                        if single_offer:
                            return
                    else:
                        response.raise_for_status()
                        if "text/event-stream" not in response.headers.get("content-type", ""):
                            raise ValueError("Invalid Room stream content type")
                        await self.consume(response)
                        raise ConnectionError("Room observation ended")
                # Match room-client.ts. The initial burst starts together; only
                # explicit busy responses get a jittered, increasing retry.
                attempts = len(self.busy_responses) - 1
                backoff = min(10.0, 0.25 * 2 ** min(attempts, 6))
                jitter = randbelow(1_000_000) / 1_000_000 * backoff * 0.25
                delay = max(wait, backoff) + jitter
                self.retry_delays.append(delay)
                await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))
            raise TimeoutError("No Room observation before deadline")
        except Exception as exc:
            self.fault = type(exc).__name__
        finally:
            self.closed_ns = time.monotonic_ns()
            self.closed.set()
            self.ready.set()

    async def consume(self, response: httpx.Response) -> None:
        started = False
        declared: dict[str, str] = {}
        active: dict[str, list[str]] = {}
        pending: dict[str, str] = {}
        async for event in frames(response):
            kind = event["type"]
            if self.capture:
                if len(self.transcript) >= 256:
                    raise ValueError("Unexpected volume in the bounded reconnect observation")
                self.transcript.append(event)
            if not started:
                if kind != "RUN_STARTED" or event.get("threadId") != str(self.room_id):
                    raise ValueError("Room observation did not start in its expected thread")
                started = True
                self.opened_ns = time.monotonic_ns()
                self.ready.set()
                continue
            if kind == "CUSTOM" and event["name"] == "moldy.room.message":
                value = event["value"]
                message = value["message"]
                key = message["id"]
                if (
                    value.get("roomId") != str(self.room_id)
                    or value.get("assignmentId") is not None
                    or value.get("version") != 1
                    or message.get("version") != 1
                    or message.get("state") != "posted"
                    or not isinstance(message.get("body"), str)
                    or key in declared
                    or key in self.applied
                ):
                    raise ValueError("Invalid posted message metadata in the benchmark room")
                declared[key] = message["body"]
            elif kind == "TEXT_MESSAGE_START":
                key = event["messageId"]
                if (
                    key not in declared
                    or key in active
                    or key in pending
                    or event.get("role") != "user"
                ):
                    raise ValueError("Invalid text start for an expected Room post")
                active[key] = []
            elif kind == "TEXT_MESSAGE_CONTENT":
                active[event["messageId"]].append(event["delta"])
            elif kind == "TEXT_MESSAGE_END":
                key = event["messageId"]
                pending[key] = "".join(active.pop(key))
                if pending[key] != declared[key]:
                    raise ValueError("Declared Room message differs from its text deltas")
            elif kind == "CUSTOM" and event["name"] == "moldy.room.cursor":
                value = event["value"]
                if (
                    value.get("version") != 1
                    or value.get("roomId") != str(self.room_id)
                    or value.get("assignmentId") is not None
                ):
                    raise ValueError("Cursor crossed the Room observation scope")
                cursor = value.get("cursor")
                if not isinstance(cursor, str) or not cursor:
                    raise ValueError("Empty Room cursor")
                if active or pending.keys() != declared.keys():
                    raise ValueError("Room cursor advanced before the complete message group")
                self.cursor = cursor
                now = time.monotonic_ns()
                self.applied.update({key: (body, now) for key, body in pending.items()})
                declared.clear()
                pending.clear()
            elif kind in ("RUN_ERROR", "RUN_FINISHED", "RUN_STARTED"):
                if kind == "RUN_ERROR":
                    code = event.get("code")
                    self.terminal_code = (
                        code
                        if code
                        in {
                            "AG_UI_READ_DENIED",
                            "AG_UI_READ_UNAVAILABLE",
                            "AG_UI_SNAPSHOT_REQUIRED",
                        }
                        else "UNKNOWN"
                    )
                raise ValueError(f"Unexpected Room observation lifecycle transition {kind}")
            else:
                raise ValueError("A human-only Room timeline delivered an unexpected frame")


async def snapshot_cursor(actor: Any, room_id: UUID, replica: int) -> str:
    response = await actor.client(replica).get(f"/api/rooms/{room_id}/snapshot")
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # Only retain known product codes from the disposable replicas.
        code = "UNKNOWN"
        if "application/json" in response.headers.get("content-type", ""):
            try:
                payload = response.json()
            except ValueError:
                payload = None
            error = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error, dict) and error.get("code") in (
                "ROOM_READ_BUSY",
                "AG_UI_READ_UNAVAILABLE",
                "AG_UI_SNAPSHOT_REQUIRED",
            ):
                code = error["code"]
        exc.add_note(f"Room snapshot preparation failed on replica {replica}: {code}")
        raise
    data = response.json()
    if data.get("roomId") != str(room_id):
        raise ValueError("Snapshot returned another Room")
    cursor = data["cursor"]
    if not isinstance(cursor, str) or not cursor:
        raise ValueError("Missing Room snapshot cursor")
    return cursor


@asynccontextmanager
async def connections(
    readers: list[RoomReader], *, seconds: int, simultaneous: bool, single_offer: bool = False
) -> AsyncIterator[list[RoomReader]]:
    tasks: list[asyncio.Task] = []

    async def open_one(reader: RoomReader) -> None:
        deadline = time.monotonic() + seconds
        tasks.append(asyncio.create_task(reader.run(deadline, single_offer=single_offer)))
        await asyncio.wait_for(reader.ready.wait(), timeout=seconds)
        if single_offer and reader.busy_responses and not reader.fault:
            return
        if reader.fault or not reader.opened_ns:
            raise RuntimeError(f"Room reader admission failed ({reader.fault}, {reader.statuses})")

    try:
        if simultaneous:
            async with asyncio.TaskGroup() as group:
                for reader in readers:
                    group.create_task(open_one(reader))
        else:
            for reader in readers:
                await open_one(reader)
        yield [reader for reader in readers if reader.opened_ns]
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def admission(readers: list[RoomReader]) -> dict:
    accepted = sum(bool(x.statuses) and x.statuses[0] == 200 for x in readers)
    delays = [delay for reader in readers for delay in reader.retry_delays]
    return {
        "readers": len(readers),
        "first_attempt_accepted": accepted,
        "first_attempt_success_rate": accepted / len(readers),
        "http_statuses": dict(Counter(status for x in readers for status in x.statuses)),
        "busy_retry_after_seconds": dict(
            Counter(delay for reader in readers for _, delay in reader.busy_responses)
        ),
        "scheduled_retries": len(delays),
        "retry_delay_range_seconds": [round(min(delays), 3), round(max(delays), 3)]
        if delays
        else [],
        "application_errors": dict(Counter(x.fault for x in readers if x.fault)),
        "stream_terminal_errors": dict(
            Counter(x.terminal_code for x in readers if x.terminal_code)
        ),
    }
