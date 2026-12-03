"""Encode one authorized application group; recovery happens after its final frame."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING

import anyio
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from app.services.room_timeline_audience import DENIED, RESET, UNAVAILABLE
from app.services.room_timeline_cursor import TimelinePosition, seal_position

if TYPE_CHECKING:
    from uuid import UUID

    from app.authz.org_context import OrgContext
    from app.models.room_journal import RoomEvent
    from app.services.room_timeline_scope import RoomTimelineScope

Frame = dict[str, object]


def encode_frame(frame: Frame) -> bytes:
    return (
        b"data: " + json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode() + b"\n\n"
    )


@dataclass(frozen=True, slots=True)
class OutgoingGroup:
    event_id: UUID
    frames: tuple[bytes, ...]
    private: bool
    intermediate: UUID | None

    @property
    def size(self) -> int:
        return sum(map(len, self.frames))


def encode_group(
    actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent, projected: list[Frame]
) -> OutgoingGroup | None:
    if not projected:
        return None
    cursor = seal_position(
        actor,
        scope.room_id,
        scope.assignment_id,
        scope.visibility_digest,
        "stream",
        TimelinePosition(event.seq, event.seq),
    )
    marker = encode_frame(
        {
            "type": "CUSTOM",
            "name": "moldy.room.cursor",
            "value": {
                "version": 1,
                "roomId": str(scope.room_id),
                "assignmentId": str(scope.assignment_id) if scope.assignment_id else None,
                "cursor": cursor,
            },
        }
    )
    intermediate = (
        event.assignment_id
        if event.kind == "assignment.status" and event.status in ("queued", "running")
        else None
    )
    linked_message = False
    for frame in projected:
        value = frame.get("value")
        if isinstance(value, dict):
            message = value.get("message")
            if isinstance(message, dict) and message.get("replyToId") is not None:
                linked_message = True
                break
    return OutgoingGroup(
        event.id,
        (*map(encode_frame, projected), marker),
        linked_message
        or scope.assignment_id is not None
        or event.audience == "requester"
        or event.kind
        in {
            "approval.status",
            "wait.status",
            "file.published",
            "result.published",
            "assignment.status",
        },
        intermediate,
    )


def terminal(code: str) -> bytes:
    if code == "ROOM_STREAM_OVERFLOW":
        code = RESET
    if code not in {RESET, DENIED, UNAVAILABLE}:
        code = UNAVAILABLE
    return encode_frame({"type": "RUN_ERROR", "code": code, "message": "Room observation ended."})


class ObservationResponse(StreamingResponse):
    """The subscription belongs to the ASGI response, even before its first body iteration."""

    def __init__(
        self, body: AsyncIterator[bytes], owned: AsyncExitStack, *, on_stall: Callable[[], None]
    ) -> None:
        super().__init__(
            body,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "private, no-store",
                "X-Accel-Buffering": "no",
            },
        )
        self._owned = owned
        self._on_stall = on_stall

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def bounded_send(message: Message) -> None:
            try:
                async with asyncio.timeout(3):
                    await send(message)
            except TimeoutError:
                self._on_stall()
                raise OSError("Room stream write stalled") from None

        # An idle subscriber might not write again for a full heartbeat interval.
        # Observe disconnects on every ASGI version, including send-error-based 2.4.
        sender = asyncio.create_task(self.stream_response(bounded_send))
        disconnect = asyncio.create_task(self.listen_for_disconnect(receive))
        tasks = (sender, disconnect)
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                await task
        except OSError:
            raise ClientDisconnect() from None
        finally:
            for task in tasks:
                task.cancel()
            with anyio.CancelScope(shield=True):
                await asyncio.gather(*tasks, return_exceptions=True)
                await self._owned.aclose()
