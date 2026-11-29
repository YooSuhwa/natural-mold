"""A run's committed events, followed by a reader in another process.

The process that executes a run stores its events as it goes. A response that used to be
fed by that process's memory (a legacy SSE response, an Agent API stream) follows the
stored events instead when the run executes somewhere else: each read runs under the
reader's own authorization and a wake only shortens the sleep between two reads. A reader
whose right to the run can be written as a predicate has it evaluated in the statement
that reads the events, so a read is one statement and decides on the same snapshot.

When the stream ends depends on who wrote the events:

* A chat run stores its last event in the transaction that ends the run, so its stream
  ends once the run is no longer active. The run row is read before the events: whatever
  was committed with the run's end is then in the same read.
* A writer that ends its run first and stores its last events afterwards (an Agent API
  stream) names its closing events (``end_events``): the stream ends with one of them.

A run that ended without its closing event (its executor died, or the run went stale) is
reported as ``RunLost``.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import (
    ColumnElement,
    RowMapping,
    Subquery,
    and_,
    case,
    func,
    literal,
    null,
    select,
    true,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.jobs import wake
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent, MessageEventChunk

# Between two reads while wakes arrive from every process, and while they do not.
_HEARD_SECONDS: Final = 5.0
_UNHEARD_SECONDS: Final = 0.5
# How long a writer may take to store its closing event after its run has ended.
_CLOSING_SECONDS: Final = 15.0
# Reads that failed in a row before the stream gives up.
_READ_FAILURES: Final = 20


class RunLost(Exception):
    """The run ended without the end of its stream (its executor died or was lost)."""


@dataclass(frozen=True, slots=True)
class JoinedReadGrant:
    """A grant of at most one row. Check its fields before releasing the joined batch."""

    source: Subquery
    check: Callable[[RowMapping], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class CommittedRun:
    """What a reader follows, and how it opens an authorized session for each read."""

    conversation_id: uuid.UUID
    run_id: uuid.UUID
    trace_id: str
    session: Callable[[], Any]
    authorize: Callable[[AsyncSession], Awaitable[None]] | JoinedReadGrant
    # Closing events of a writer that stores them after its run has ended.
    end_events: Collection[str] = ()
    # The reader's right to the run as a predicate. It is then read in the statement that
    # reads the events, and ``authorize`` is asked only when it is false: the predicate
    # may be narrower than the full check, never wider.
    grant: ColumnElement[bool] | None = None


@dataclass(slots=True)
class _Cursor:
    after_id: str | None
    wait_for_cursor: bool = False
    watermark: int = 0
    first: bool = True
    seen: set[str] = field(default_factory=set)

    def take(self, events: list[dict[str, Any]], watermark: int) -> list[dict[str, Any]]:
        """Advance past a successful read; the events not delivered yet, in stored order."""
        out: list[dict[str, Any]] = []
        for event in events:
            ident = event.get("id")
            if isinstance(ident, str) and ident:
                if ident in self.seen:
                    continue
                self.seen.add(ident)
            out.append(event)
        first, self.first, self.watermark = self.first, False, watermark
        if self.after_id is None:
            return out
        # The reader already has everything up to ``after_id``. An ID that is not among
        # the stored events replays nothing; later events are still delivered.
        for index, event in enumerate(out):
            if event.get("id") == self.after_id:
                self.after_id = None
                return out[index + 1 :]
        # A live SSE consumer can have a real run cursor that is still buffered by
        # the writer. Never replay the prefix just because the database is behind.
        if first or self.wait_for_cursor:
            return []
        self.after_id = None
        return out


@dataclass(frozen=True, slots=True)
class _Read:
    events: list[dict[str, Any]]
    watermark: int
    stored: bool  # the turn has a trace row
    status: str | None  # the run's status, ``None`` when the reader cannot see the run
    active: bool


async def _read(db: AsyncSession, target: CommittedRun, cursor: _Cursor) -> _Read:
    # One snapshot covers the run state and the journal tail. An outer join from a
    # single row also represents the interval before the first event has been stored.
    order = (MessageEventChunk.seq_start, MessageEventChunk.created_at)
    prefix = (
        case((func.row_number().over(order_by=order) == 1, MessageEvent.events))
        if cursor.first
        else null()
    )
    statement = (
        select(
            ConversationRun.status,
            ConversationRun.is_active,
            MessageEvent.id.label("record_id"),
            prefix.label("legacy_events"),
            MessageEventChunk.seq_end,
            MessageEventChunk.events,
            (literal(True) if target.grant is None else target.grant).label("granted"),
        )
        .select_from(select(literal(1)).subquery())
        .outerjoin(
            ConversationRun,
            and_(
                ConversationRun.id == target.run_id,
                ConversationRun.conversation_id == target.conversation_id,
            ),
        )
        .outerjoin(
            MessageEvent,
            and_(
                MessageEvent.assistant_msg_id == target.trace_id,
                MessageEvent.conversation_id == target.conversation_id,
            ),
        )
        .outerjoin(
            MessageEventChunk,
            and_(
                MessageEventChunk.message_event_id == MessageEvent.id,
                MessageEventChunk.conversation_id == MessageEvent.conversation_id,
                MessageEventChunk.assistant_msg_id == MessageEvent.assistant_msg_id,
                MessageEventChunk.seq_start > cursor.watermark,
            ),
        )
        .order_by(*order)
    )
    if isinstance(target.authorize, JoinedReadGrant):
        grant = target.authorize.source
        statement = statement.outerjoin(grant, true()).add_columns(*grant.c)
    elif target.grant is None:
        await target.authorize(db)
    rows = await db.execute(statement)
    events: list[dict[str, Any]] = []
    watermark = cursor.watermark
    batch = rows.mappings().all()
    head = batch[0]
    if isinstance(target.authorize, JoinedReadGrant):
        await target.authorize.check(head)
    elif not head["granted"]:
        # The fast predicate may be narrower than the full policy.
        await target.authorize(db)
    events.extend(head["legacy_events"] or [])
    for row in batch:
        if row["seq_end"] is not None:
            events.extend(row["events"] or [])
            watermark = max(watermark, row["seq_end"])
    return _Read(
        events,
        watermark,
        head["record_id"] is not None,
        head["status"],
        bool(head["is_active"]),
    )


async def follow(
    target: CommittedRun, *, after_id: str | None = None
) -> AsyncGenerator[dict[str, Any], None]:
    """The run's stored events after ``after_id``, then new ones as they are committed.

    Ends with the run (or with one of the target's closing events). Raises ``RunLost``
    when the run ended without the end of its stream. A reader whose access was revoked
    gets no further event.
    """
    cursor = _Cursor(
        after_id, wait_for_cursor=bool(after_id and after_id.startswith(f"{target.trace_id}-"))
    )
    loop = asyncio.get_running_loop()
    closing_until: float | None = None
    failures = 0
    with wake.Waiter(target.conversation_id, target.run_id) as woken:
        while True:
            try:
                async with target.session() as db:
                    read = await _read(db, target, cursor)
            except AppError as error:
                if error.status in {401, 403, 404} or error.code == "no_organization":
                    return
                raise
            except SQLAlchemyError:
                # A failed read is retried on the timer: what was committed is still
                # there, and nothing of this read was delivered or skipped.
                failures += 1
                if failures >= _READ_FAILURES:
                    raise RunLost from None
                await asyncio.sleep(_UNHEARD_SECONDS)
                continue
            failures = 0
            closed = False
            for event in cursor.take(read.events, read.watermark):
                yield event
                closed = closed or event.get("event") in target.end_events
            if closed:
                return
            if read.active:
                await woken.wait(wake.poll_seconds(_UNHEARD_SECONDS, _HEARD_SECONDS))
                continue
            if not target.end_events:
                # The run's own transaction stored its last event: everything was read.
                if read.status == "stale" or not read.stored:
                    raise RunLost
                return
            # The writer stores its closing event after the run ended: wait for it, but
            # not for a writer that is gone.
            if read.status in {None, "stale"}:
                raise RunLost
            if closing_until is None:
                closing_until = loop.time() + _CLOSING_SECONDS
            remaining = closing_until - loop.time()
            if remaining <= 0:
                raise RunLost
            await woken.wait(min(remaining, wake.poll_seconds(_UNHEARD_SECONDS, _HEARD_SECONDS)))


__all__ = ["CommittedRun", "JoinedReadGrant", "RunLost", "follow"]
