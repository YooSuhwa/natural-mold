"""Product command and observation boundaries shared by multi-replica acceptance probes."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import httpx


def command_input(
    room_id: str | UUID, operation: str, client_request_id: str | UUID, **fields: Any
) -> dict[str, Any]:
    key = str(client_request_id)
    return {
        "protocolVersion": "1.0",
        "threadId": str(room_id),
        "runId": f"mctl1:{operation}:{key}",
        "messages": [],
        "state": {},
        "tools": [],
        "context": [],
        "forwardedProps": {
            "moldy": {"operation": operation, "clientRequestId": key, **fields}
        },
    }


async def frames(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    parts: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            parts.append(line[5:].removeprefix(" "))
        elif line == "" and parts:
            frame = json.loads("\n".join(parts))
            if not isinstance(frame, dict) or not isinstance(frame.get("type"), str):
                raise AssertionError("Expected a typed AG-UI frame")
            yield frame
            parts.clear()
    if parts:
        raise AssertionError("SSE closed within a data frame")


async def command(
    client: httpx.AsyncClient, room_id: str | UUID, payload: dict
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    path = f"/api/rooms/{room_id}/commands"
    async with client.stream("POST", path, json=payload) as response:
        if (
            response.status_code != 200
            or "text/event-stream" not in response.headers.get("content-type", "")
        ):
            await response.aread()
            try:
                body = response.json()
            except ValueError:
                body = {}
            issue = (
                body.get("error") or body.get("detail")
                if isinstance(body, dict)
                else None
            )
            code = issue.get("code") if isinstance(issue, dict) else None
            safe_code = (
                code
                if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code)
                else "unknown"
            )
            raise AssertionError(
                f"Room command returned HTTP {response.status_code} ({safe_code}) without its event stream"
            )
        events = [frame async for frame in frames(response)]
    if [e["type"] for e in events] != ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]:
        raise AssertionError(
            "Room command did not return the expected three-frame receipt"
        )
    first, event, last = events
    for boundary in (first, last):
        if (boundary["runId"], boundary["threadId"]) != (
            payload["runId"],
            payload["threadId"],
        ):
            raise AssertionError("Command receipt changed control run or room")
    value = event["value"]
    args = payload["forwardedProps"]["moldy"]
    if event["name"] != "moldy.command_receipt" or (
        value.get("operation"),
        value.get("clientRequestId"),
        value.get("status"),
    ) != (args["operation"], args["clientRequestId"], "accepted"):
        raise AssertionError("Received the wrong command receipt")
    UUID(str(value["receiptId"]))
    return value, events


async def post(
    client: httpx.AsyncClient,
    room_id: str | UUID,
    text: str,
    *,
    key: str | UUID | None = None,
    recipient_ids: tuple = (),
) -> dict[str, Any]:
    payload = command_input(
        room_id,
        "room_post",
        key or uuid4(),
        text=text,
        recipientIds=[{"kind": "agent", "id": str(target)} for target in recipient_ids],
        audience="room" if recipient_ids else "humans",
    )
    receipt, _ = await command(client, room_id, payload)
    return receipt


class Observation:
    def __init__(self, response: httpx.Response, room_id: UUID):
        self.room_id = room_id
        self.frames = frames(response)
        self.received: list[dict] = []
        self.cursor: str | None = None

    async def read_until(
        self, predicate: Callable[[dict], bool], seconds: float = 15.0
    ) -> dict:
        async with asyncio.timeout(seconds):
            async for frame in self.frames:
                self.received.append(frame)
                if (
                    frame["type"] == "CUSTOM"
                    and frame.get("name") == "moldy.room.cursor"
                ):
                    value = frame["value"]
                    if value.get("roomId") != str(self.room_id) or not value.get(
                        "cursor"
                    ):
                        raise AssertionError("Unexpected Room cursor scope")
                    self.cursor = value["cursor"]
                if predicate(frame):
                    return frame
        raise AssertionError("Observation finished without the expected product frame")


@asynccontextmanager
async def observe(
    client: httpx.AsyncClient,
    room_id: UUID,
    *,
    after: str | None = None,
    tag: str | None = None,
) -> AsyncIterator[Observation]:
    headers = {"x-rooms-probe-reader": tag} if tag else {}
    async with client.stream(
        "GET",
        f"/api/rooms/{room_id}/ag-ui",
        params={"after": after} if after else {},
        headers=headers,
        timeout=httpx.Timeout(15, read=None),
    ) as response:
        if response.status_code != 200:
            raise AssertionError(
                f"Room observation returned HTTP {response.status_code}"
            )
        if "no-store" not in response.headers.get("cache-control", ""):
            raise AssertionError(
                "Room observation may not be retained by shared caches"
            )
        stream = Observation(response, room_id)
        first = await stream.read_until(lambda _: True)
        if (first["type"], first.get("threadId")) != ("RUN_STARTED", str(room_id)):
            raise AssertionError("Observation began with a different Room")
        yield stream
