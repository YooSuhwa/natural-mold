"""One shared journal reader per replica and room. Only internal sequence keys are cached."""

from __future__ import annotations

# ruff: noqa: SLF001 -- the room reader and its subscriptions share one private event-loop state.
import asyncio
import logging
from collections import Counter, OrderedDict, deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager, asynccontextmanager
from contextvars import Context
from dataclasses import dataclass
from itertools import pairwise
from os import getpid
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid4

from app.services.room_timeline_stream_capacity import RoomStreamBusy, RoomStreamCapacity
from app.services.room_timeline_stream_queue import RoomOutboundQueue, RoomStreamClosed
from app.services.room_timeline_stream_watermarks import ReadWatermarks, RoomWatermarks

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RoomStreamKey:
    tenant_id: UUID
    org_id: UUID
    room_id: UUID


@dataclass(frozen=True, slots=True)
class RoomStreamMember:
    subscription_id: UUID
    user_id: UUID
    assignment_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class RoomEventRef:
    seq: int
    event_id: UUID


@dataclass(frozen=True, slots=True)
class RoomStreamStats:
    active_rooms: int
    subscribers: int
    queued_candidates: int
    queued_outbound: int
    queued_bytes: int
    overflows_total: int
    journal_reads_total: int
    idle_checks_total: int
    active_db_sections: int
    watermark_batches_total: int


class _Waiter(Protocol):
    async def wait(self, seconds: float) -> bool: ...


type ReadPage = Callable[[RoomStreamKey, int, int], Awaitable[Sequence[RoomEventRef]]]
type CheckAudience = Callable[
    [RoomStreamKey, tuple[RoomStreamMember, ...]], Awaitable[Mapping[UUID, str | None]]
]
type Listen = Callable[[RoomStreamKey], AbstractContextManager[_Waiter]]


class RoomTimelineSubscription[T]:
    def __init__(self, reader: _RoomReader[T], member: RoomStreamMember) -> None:
        self.member = member
        self._reader = reader
        self._after: int | None = None
        self._closed: str | None = None
        self._pending: asyncio.Future[tuple[RoomEventRef, ...]] | None = None
        self._requested_at = 0.0
        self.outbound: RoomOutboundQueue[T] = RoomOutboundQueue(self.close)

    def start_after(self, watermark: int) -> None:
        """Install the server-only position from the authorized snapshot or decoded cursor."""
        self.ensure_open()
        if self._after is not None or watermark < 0:
            raise ValueError("Invalid initial Room journal position")
        self._after = watermark
        if self._reader.head is None:
            self._reader.head = self._reader.cache_after = watermark
            self._reader.poke()

    def ensure_open(self) -> None:
        if self._closed:
            raise RoomStreamClosed(self._closed)

    async def next_candidates(self) -> tuple[RoomEventRef, ...]:
        """Only internal keys. Project for this recipient and recheck at transmission."""
        self.ensure_open()
        after = self._after
        if after is None or self._pending is not None:
            raise RuntimeError("A started Room subscription has one consumer")
        reader = self._reader
        page = reader.cached_page(after)
        if not page:
            future = self._pending = asyncio.get_running_loop().create_future()
            self._requested_at = monotonic()
            if after < reader.cache_after:
                reader.poke()
            try:
                page = await future
            finally:
                self._pending = None
        self.ensure_open()
        self._after = page[-1].seq
        return page

    def close(self, code: str = "ROOM_STREAM_CLOSED") -> None:
        if self._closed is not None:
            return
        self._closed = code
        self.outbound.close(code)
        if self._pending is not None and not self._pending.done():
            self._pending.set_exception(RoomStreamClosed(code))
        self._reader.remove(self, code)


class _RoomReader[T]:
    def __init__(self, hub: RoomTimelineHub[T], key: RoomStreamKey) -> None:
        self.hub = hub
        self.key = key
        self.members: dict[UUID, RoomTimelineSubscription[T]] = {}
        self.head: int | None = None
        self.cache_after = 0
        self.cache: deque[RoomEventRef] = deque()
        self.history: OrderedDict[int, tuple[RoomEventRef, ...]] = OrderedDict()
        self.reads = self.checks = self.overflows = 0
        self._listener = hub._listen(key)
        self._waiter = self._listener.__enter__()  # Registration precedes the caller's snapshot.
        self.retired = asyncio.Event()
        # The first HTTP caller's credentials, decision memo and tracing context
        # must never become the inherited context of a replica-shared reader.
        self.task = asyncio.create_task(
            self.run(), name=f"room-timeline:{key.room_id}", context=Context()
        )
        self.task.add_done_callback(self._retire, context=Context())

    def poke(self) -> None:
        self.hub._notify(self.key)

    def remove(self, sub: RoomTimelineSubscription[T], code: str) -> None:
        del self.members[sub.member.subscription_id]
        hub = self.hub
        hub._decrement(self.key.tenant_id, sub.member.user_id)
        if code == "ROOM_STREAM_OVERFLOW":
            self.overflows += 1
            hub._overflows += 1
        if not self.members and not self.task.done():
            self.task.cancel()

    def _retire(self, _task: asyncio.Task[None]) -> None:
        try:
            self._listener.__exit__(None, None, None)
        finally:
            self.cache.clear()
            self.history.clear()
            if self.hub._rooms.get(self.key) is self:
                del self.hub._rooms[self.key]
            if self.hub._watermarks is not None:
                self.hub._watermarks.forget(self.key, self.hub.active_keys())
            self.retired.set()

    async def _read(self, after: int) -> tuple[RoomEventRef, ...]:
        self.reads += 1
        self.hub._reads += 1
        async with self.hub.capacity.database():
            page = tuple(await self.hub._read(self.key, after, self.hub.page_size))
        if len(page) > self.hub.page_size or any(
            seq <= prev for prev, seq in pairwise((after, *(row.seq for row in page)))
        ):
            raise ValueError("Invalid Room journal page")
        return page

    def _deliver(self, after: int, page: tuple[RoomEventRef, ...]) -> None:
        if not page:
            return
        for sub in self.members.values():
            pos, future = sub._after, sub._pending
            if (
                future is not None
                and not future.done()
                and pos is not None
                and after <= pos < page[-1].seq
            ):
                future.set_result(tuple(row for row in page if row.seq > pos))

    def cached_page(self, after: int) -> tuple[RoomEventRef, ...]:
        if after >= self.cache_after:
            return tuple(row for row in self.cache if row.seq > after)[: self.hub.page_size]
        for start, page in reversed(self.history.items()):
            if start <= after < page[-1].seq:
                return tuple(row for row in page if row.seq > after)
        return ()

    async def _check(self) -> None:
        for sub in tuple(self.members.values()):
            sub.outbound.check_age()
        members = tuple(s.member for s in self.members.values() if s._after is not None)
        if not members:
            return
        self.checks += 1
        self.hub._checks += 1
        async with self.hub.capacity.database():
            decisions = await self.hub._check(self.key, members)
        for member in members:
            code = decisions.get(member.subscription_id, "AG_UI_READ_UNAVAILABLE")
            if code and (sub := self.members.get(member.subscription_id)) is not None:
                sub.close(code)

    async def run(self) -> None:
        # Keep each room on a fixed cadence without making every replica check
        # every room against the database and OpenFGA on the same clock tick.
        interval = self.hub.interval
        phase = (hash((self.key.room_id, getpid())) % 1024) * interval / 1024
        check_at = monotonic()
        read_live = True
        try:
            while self.members:
                if monotonic() >= check_at:
                    await self._check()
                    now = monotonic()
                    check_at = now + (interval - (now - phase) % interval)
                if self.head is not None and self.members:
                    after = self.head
                    page = await self._read(after) if read_live else ()
                    if page:
                        self._deliver(after, page)
                        self.head = page[-1].seq
                        self.cache.extend(page)
                        while len(self.cache) > self.hub.cache_size:
                            self.cache_after = self.cache.popleft().seq
                    # Coalesce catch-up across old cursors; service the live tail first.
                    behind = [
                        (s._requested_at, position, s)
                        for s in self.members.values()
                        if (position := s._after) is not None
                        and position < self.cache_after
                        and s._pending is not None
                        and not s._pending.done()
                    ]
                    if behind:
                        # A fast reader replaying years of history must not starve another
                        # old reader or the live tail. Serve the longest outstanding request.
                        _, start, _ = min(behind, key=lambda item: item[0])
                        history = self.cached_page(start)
                        if not history:
                            history = await self._read(start)
                            if history:
                                self.history[start] = history
                                if len(self.history) > self.hub.cache_size // self.hub.page_size:
                                    self.history.popitem(last=False)
                        if history:
                            self._deliver(start, history)
                        else:
                            for _, pos, sub in behind:
                                if pos == start:
                                    sub.close("AG_UI_SNAPSHOT_REQUIRED")
                    if len(page) == self.hub.page_size or behind:
                        read_live = len(page) == self.hub.page_size
                        await asyncio.sleep(0)
                        continue
                heard = await self._waiter.wait(max(0, check_at - monotonic()))
                read_live = True
                if not heard and self.head is not None and self.hub._watermarks is not None:
                    read_live = await self.hub._watermarks.after(
                        self.key, self.head, self.hub.active_keys
                    )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("Room reader refresh failed (%s)", type(error).__name__)
            for sub in tuple(self.members.values()):
                sub.close("AG_UI_READ_UNAVAILABLE")


class RoomTimelineHub[T]:
    def __init__(
        self,
        *,
        read: ReadPage,
        check: CheckAudience,
        listen: Listen,
        notify: Callable[[RoomStreamKey], None],
        capacity: RoomStreamCapacity | None = None,
        read_watermarks: ReadWatermarks | None = None,
        interval: float = 1.0,
        page_size: int = 32,
        cache_size: int = 128,
        max_rooms: int = 256,
        max_per_user: int = 8,
        max_per_tenant: int = 512,
        max_subscribers: int = 2048,
    ) -> None:
        if (
            min(interval, page_size, max_rooms, max_per_user, max_per_tenant, max_subscribers) <= 0
            or cache_size < page_size
        ):
            raise ValueError("Invalid Room reader limits")
        self.capacity = capacity or RoomStreamCapacity()
        self._watermarks = (
            RoomWatermarks(read_watermarks, capacity=self.capacity, interval=interval)
            if read_watermarks is not None
            else None
        )
        self.interval, self.page_size, self.cache_size = interval, page_size, cache_size
        self._max_rooms, self._max_user = max_rooms, max_per_user
        self._max_tenant, self._max_total = max_per_tenant, max_subscribers
        self._read, self._check, self._listen, self._notify = read, check, listen, notify
        self._rooms: dict[RoomStreamKey, _RoomReader[T]] = {}
        self._users: Counter[tuple[UUID, UUID]] = Counter()
        self._tenants: Counter[UUID] = Counter()
        self._total = self._reads = self._checks = self._overflows = 0
        self._closed = False

    def _decrement(self, tenant: UUID, user: UUID) -> None:
        self._total -= 1
        self._users[tenant, user] -= 1
        self._tenants[tenant] -= 1
        if not self._users[tenant, user]:
            del self._users[tenant, user]
        if not self._tenants[tenant]:
            del self._tenants[tenant]

    @asynccontextmanager
    async def subscribe(
        self,
        key: RoomStreamKey,
        *,
        user_id: UUID,
        subscription_id: UUID | None = None,
        assignment_id: UUID | None = None,
    ) -> AsyncIterator[RoomTimelineSubscription[T]]:
        while (room := self._rooms.get(key)) is not None and not room.members:
            await room.retired.wait()
        if self._closed:
            raise RoomStreamBusy()
        if self._users[key.tenant_id, user_id] >= self._max_user:
            raise RoomStreamBusy(429)
        if self._tenants[key.tenant_id] >= self._max_tenant or self._total >= self._max_total:
            raise RoomStreamBusy()
        if room is None:
            if len(self._rooms) >= self._max_rooms:
                raise RoomStreamBusy()
            room = self._rooms[key] = _RoomReader(self, key)
        member = RoomStreamMember(subscription_id or uuid4(), user_id, assignment_id)
        if member.subscription_id in room.members:
            raise ValueError("Duplicate Room subscription")
        sub = RoomTimelineSubscription[T](room, member)
        room.members[member.subscription_id] = sub
        self._tenants[key.tenant_id] += 1
        self._users[key.tenant_id, user_id] += 1
        self._total += 1
        try:
            yield sub
        finally:
            sub.close()
            if not room.members:
                await room.retired.wait()

    def active_keys(self) -> tuple[RoomStreamKey, ...]:
        return tuple(self._rooms)

    async def close(self) -> None:
        """Drop private queues and unregister all waiters when this replica shuts down."""
        self._closed = True
        rooms = tuple(self._rooms.values())
        for room in rooms:
            for sub in tuple(room.members.values()):
                sub.close("AG_UI_READ_UNAVAILABLE")
        await asyncio.gather(*(room.retired.wait() for room in rooms))

    def stats(self, key: RoomStreamKey | None = None) -> RoomStreamStats:
        rooms = tuple(r for k, r in self._rooms.items() if key is None or k == key)
        queues = [s.outbound for r in rooms for s in r.members.values()]
        return RoomStreamStats(
            len(rooms),
            len(queues),
            sum(len(r.cache) + sum(map(len, r.history.values())) for r in rooms),
            sum(map(len, queues)),
            sum(q.queued_bytes for q in queues),
            self._overflows if key is None else sum(r.overflows for r in rooms),
            self._reads if key is None else sum(r.reads for r in rooms),
            self._checks if key is None else sum(r.checks for r in rooms),
            self.capacity.active_db_sections,
            self._watermarks.batches if self._watermarks is not None else 0,
        )
