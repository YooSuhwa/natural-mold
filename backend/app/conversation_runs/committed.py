"""A run's committed events, followed by a reader in another process.

The process that executes a run stores its events as it goes. A response that used to be
fed by that process's memory (a legacy SSE response, an Agent API stream) follows the
stored events instead when the run executes somewhere else: each read runs under the
reader's own authorization, a wake only shortens the sleep between two reads, and the
stream ends when the turn is finalized or its run is no longer active.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.jobs import wake
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent, MessageEventChunk

# Between two reads while wakes arrive from every process, and while they do not.
_HEARD_SECONDS: Final = 5.0
_UNHEARD_SECONDS: Final = 0.5
# A run that ended is read once more: its last events and the turn's end are committed
# around the same time as the run row.
_SETTLE_SECONDS: Final = 1.0
_STREAMING: Final = "streaming"


class RunLost(Exception):
    """The run is no longer active but its turn was never finalized (its executor died)."""


@dataclass(frozen=True, slots=True)
class CommittedRun:
    """What a reader follows, and how it opens an authorized session for each read."""

    conversation_id: uuid.UUID
    run_id: uuid.UUID
    trace_id: str
    session: Callable[[], Any]
    authorize: Callable[[AsyncSession], Awaitable[None]]


@dataclass(slots=True)
class _Cursor:
    after_id: str | None
    watermark: int = 0
    first: bool = True
    seen: set[str] | None = None

    def fresh(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The events not delivered yet, in stored order."""
        if self.seen is None:
            self.seen = set()
        out: list[dict[str, Any]] = []
        for event in events:
            ident = event.get("id")
            if isinstance(ident, str) and ident:
                if ident in self.seen:
                    continue
                self.seen.add(ident)
            out.append(event)
        if self.after_id is None:
            return out
        # The reader already has everything up to ``after_id``. An ID that is not among
        # the stored events replays nothing; later events are still delivered.
        for index, event in enumerate(out):
            if event.get("id") == self.after_id:
                self.after_id = None
                return out[index + 1 :]
        if not self.first:
            self.after_id = None
            return out
        return []


async def _read(
    db: AsyncSession, target: CommittedRun, cursor: _Cursor
) -> tuple[list[dict[str, Any]], bool, bool]:
    """New events, whether the turn was finalized, and whether the run is still active."""
    record = (
        await db.execute(
            select(MessageEvent.id, MessageEvent.status, MessageEvent.events).where(
                MessageEvent.assistant_msg_id == target.trace_id,
                MessageEvent.conversation_id == target.conversation_id,
            )
        )
    ).one_or_none()
    events: list[dict[str, Any]] = []
    if record is not None:
        if cursor.first:
            events.extend(record.events or [])
        chunks = await db.execute(
            select(MessageEventChunk.seq_end, MessageEventChunk.events)
            .where(
                MessageEventChunk.message_event_id == record.id,
                MessageEventChunk.conversation_id == target.conversation_id,
                MessageEventChunk.assistant_msg_id == target.trace_id,
                MessageEventChunk.seq_start > cursor.watermark,
            )
            .order_by(MessageEventChunk.seq_start, MessageEventChunk.created_at)
        )
        for seq_end, chunk in chunks:
            events.extend(chunk or [])
            cursor.watermark = max(cursor.watermark, seq_end)
    active = await db.scalar(
        select(ConversationRun.is_active).where(
            ConversationRun.id == target.run_id,
            ConversationRun.conversation_id == target.conversation_id,
        )
    )
    fresh = cursor.fresh(events)
    cursor.first = False
    return fresh, record is not None and record.status != _STREAMING, bool(active)


async def follow(
    target: CommittedRun, *, after_id: str | None = None
) -> AsyncGenerator[dict[str, Any], None]:
    """The run's stored events after ``after_id``, then new ones as they are committed.

    Ends when the turn is finalized. Raises ``RunLost`` when the run stopped being active
    without finalizing its turn. A reader whose access was revoked gets no further event.
    """
    cursor = _Cursor(after_id)
    ended = False
    with wake.Waiter(target.conversation_id, target.run_id) as woken:
        while True:
            try:
                async with target.session() as db:
                    await target.authorize(db)
                    events, finalized, active = await _read(db, target, cursor)
            except AppError as error:
                if error.status in {401, 403, 404} or error.code == "no_organization":
                    return
                raise
            except SQLAlchemyError:
                # A failed read is retried on the timer: what was committed is still there.
                await asyncio.sleep(_UNHEARD_SECONDS)
                continue
            for event in events:
                yield event
            if finalized:
                return
            if not active:
                if ended:
                    raise RunLost
                ended = True
                await asyncio.sleep(_SETTLE_SECONDS)
                continue
            await woken.wait(wake.poll_seconds(_UNHEARD_SECONDS, _HEARD_SECONDS))


__all__ = ["CommittedRun", "RunLost", "follow"]
