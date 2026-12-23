"""Exercise the replica reader without a database or an externally reachable SSE route."""

import asyncio
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import AsyncExitStack, ExitStack, contextmanager, suppress
from uuid import UUID, uuid4

import pytest

from app.services.room_timeline_stream import (
    RoomEventRef,
    RoomStreamKey,
    RoomStreamMember,
    RoomTimelineHub,
)
from app.services.room_timeline_stream_capacity import (
    _INTERACTIVE_HEAD_START_SECONDS,
    RoomStreamBusy,
    RoomStreamCapacity,
)
from app.services.room_timeline_stream_queue import RoomOutboundQueue, RoomStreamClosed


def room() -> RoomStreamKey:
    return RoomStreamKey(uuid4(), uuid4(), uuid4())


class Signal:
    def __init__(self) -> None:
        self.flag = asyncio.Event()

    async def wait(self, seconds: float) -> bool:
        try:
            async with asyncio.timeout(seconds):
                await self.flag.wait()
        except TimeoutError:
            return False
        self.flag.clear()
        return True


class Journal:
    def __init__(
        self,
        *,
        interval: float,
        page_size: int = 32,
        cache_size: int = 128,
        batch_horizons: bool = False,
    ) -> None:
        self.rows: defaultdict[RoomStreamKey, list[RoomEventRef]] = defaultdict(list)
        self.reads: Counter[tuple[RoomStreamKey, int]] = Counter()
        self.listeners: dict[RoomStreamKey, Signal] = {}
        self.denied: set[UUID] = set()
        self.checks: list[tuple[RoomStreamMember, ...]] = []
        self.horizons: list[tuple[RoomStreamKey, ...]] = []
        self.horizon_seen = asyncio.Event()
        self.db_peak = 0
        self.hub = RoomTimelineHub[bytes](
            read=self.read,
            check=self.check,
            listen=self.listen,
            notify=self.notify,
            interval=interval,
            page_size=page_size,
            cache_size=cache_size,
            read_watermarks=self.watermarks if batch_horizons else None,
        )

    async def watermarks(self, keys: tuple[RoomStreamKey, ...]) -> dict[RoomStreamKey, int]:
        self.horizons.append(keys)
        self.horizon_seen.set()
        return {key: len(self.rows[key]) for key in keys}

    @contextmanager
    def listen(self, key: RoomStreamKey) -> Iterator[Signal]:
        assert key not in self.listeners
        listener = self.listeners[key] = Signal()
        try:
            yield listener
        finally:
            del self.listeners[key]

    def notify(self, key: RoomStreamKey) -> None:
        self.listeners[key].flag.set()

    def append(self, key: RoomStreamKey, count: int = 1) -> None:
        rows = self.rows[key]
        for _ in range(count):
            rows.append(RoomEventRef(len(rows) + 1, uuid4()))

    async def read(self, key: RoomStreamKey, after: int, limit: int) -> list[RoomEventRef]:
        self.db_peak = max(self.db_peak, self.hub.capacity.active_db_sections)
        await asyncio.sleep(0)
        self.reads[key, after] += 1
        return self.rows[key][after : after + limit]

    async def check(
        self, _key: RoomStreamKey, members: tuple[RoomStreamMember, ...]
    ) -> dict[UUID, str | None]:
        self.checks.append(members)
        return {
            m.subscription_id: "AG_UI_READ_DENIED" if m.subscription_id in self.denied else None
            for m in members
        }


async def test_one_room_scan_for_100_recipients_snapshot_gap_and_missed_wake() -> None:
    j = Journal(interval=0.03)
    key = room()
    j.append(key, 2)
    async with AsyncExitStack() as stack:
        subs = [
            await stack.enter_async_context(j.hub.subscribe(key, user_id=uuid4()))
            for _ in range(100)
        ]
        assert j.hub.stats().active_rooms == len(j.listeners) == 1
        j.append(key)
        for sub in subs:
            sub.start_after(2)
        data = await asyncio.wait_for(asyncio.gather(*(s.next_candidates() for s in subs)), 1)
        assert all([r.seq for r in page] == [3] for page in data)
        assert j.reads[key, 2] == 1
        await asyncio.sleep(0.08)
        assert 1 <= j.reads[key, 3] < 8
        assert any(len(batch) == 100 for batch in j.checks)
        j.append(key)
        data = await asyncio.wait_for(asyncio.gather(*(s.next_candidates() for s in subs)), 1)
        assert all([r.seq for r in page] == [4] for page in data)
    assert not j.listeners and not j.hub.active_keys()
    assert j.hub.stats().subscribers == j.hub.stats().queued_candidates == 0


async def test_old_cursors_share_historical_read_and_live_reader_stays_current() -> None:
    j = Journal(interval=1, page_size=2, cache_size=2)
    key = room()
    j.append(key, 6)
    async with AsyncExitStack() as stack:
        active = await stack.enter_async_context(j.hub.subscribe(key, user_id=uuid4()))
        active.start_after(4)
        assert [r.seq for r in await active.next_candidates()] == [5, 6]
        late = [
            await stack.enter_async_context(j.hub.subscribe(key, user_id=uuid4())) for _ in range(3)
        ]
        for sub in late:
            sub.start_after(0)
        j.append(key)
        j.notify(key)
        current, *history = await asyncio.wait_for(
            asyncio.gather(active.next_candidates(), *(s.next_candidates() for s in late)), 1
        )
        assert [r.seq for r in current] == [7]
        assert all([r.seq for r in page] == [1, 2] for page in history)
        assert j.reads[key, 0] == 1
        for expected in ([3, 4], [5, 6], [7]):
            pages = await asyncio.wait_for(asyncio.gather(*(s.next_candidates() for s in late)), 1)
            assert all([r.seq for r in page] == expected for page in pages)


async def test_expired_session_clears_only_its_private_queue_and_bounded_slow_reader_exits() -> (
    None
):
    j = Journal(interval=0.01)
    key, user = room(), uuid4()
    async with AsyncExitStack() as stack:
        expired, slow, fast = [
            await stack.enter_async_context(j.hub.subscribe(key, user_id=user)) for _ in range(3)
        ]
        for sub in (expired, slow, fast):
            sub.start_after(0)
        expired.outbound.put(b"previously permitted", size=20)
        j.denied.add(expired.member.subscription_id)
        with pytest.raises(RoomStreamClosed, match="AG_UI_READ_DENIED"):
            await asyncio.wait_for(expired.next_candidates(), 1)
        assert len(expired.outbound) == 0 and j.hub.stats().subscribers == 2
        with pytest.raises(RoomStreamClosed, match="OVERFLOW"):
            slow.outbound.put(b"x", size=256 * 1024 + 1)
        assert j.hub.stats().overflows_total == 1 and j.hub.stats().subscribers == 1
        j.append(key)
        j.notify(key)
        assert (await fast.next_candidates())[0].seq == 1


async def test_25_busy_rooms_share_six_connections_and_same_uuid_is_scoped() -> None:
    j = Journal(interval=1, page_size=2, cache_size=2)
    keys = [room() for _ in range(24)]
    keys.append(RoomStreamKey(uuid4(), uuid4(), keys[0].room_id))
    async with AsyncExitStack() as stack:
        subs = []
        for key in keys:
            sub = await stack.enter_async_context(j.hub.subscribe(key, user_id=uuid4()))
            sub.start_after(0)
            j.append(key, 3)
            subs.append(sub)
        pages = await asyncio.wait_for(asyncio.gather(*(s.next_candidates() for s in subs)), 1)
        assert len(j.hub.active_keys()) == 25
        assert len({p[0].event_id for p in pages}) == 25
        assert 1 < j.db_peak <= 6
    assert j.hub.stats().active_db_sections == j.hub.stats().active_rooms == 0


async def test_queue_byte_age_count_and_only_adjacent_intermediate_status_coalesces() -> None:
    now = [0.0]
    errors: list[str] = []
    queue = RoomOutboundQueue[bytes](
        errors.append, max_entries=3, max_bytes=10, max_age=3, clock=lambda: now[0]
    )
    assignment = uuid4()
    queue.put(b"a", size=1, intermediate_assignment=assignment)
    queue.put(b"b", size=1, intermediate_assignment=assignment)
    queue.put(b"message", size=7)
    queue.put(b"c", size=1, intermediate_assignment=assignment)
    assert [await queue.get(), await queue.get(), await queue.get()] == [b"b", b"message", b"c"]
    queue.put(b"d", size=1)
    now[0] = 3.0
    with pytest.raises(RoomStreamClosed, match="OVERFLOW"):
        await queue.get()
    assert errors == ["ROOM_STREAM_OVERFLOW"] and not len(queue) and queue.queued_bytes == 0
    for i in (0, 1):
        queue = RoomOutboundQueue[bytes](errors.append, max_entries=1, max_bytes=2)
        queue.put(b"x", size=1)
        with pytest.raises(RoomStreamClosed, match="OVERFLOW"):
            queue.put(b"x", size=i + 1)
        assert not len(queue)


async def test_waiting_producer_resumes_on_last_entry_and_closes_on_revocation_or_age() -> None:
    now = [0.0]
    errors: list[str] = []
    queue = RoomOutboundQueue[bytes](errors.append, max_age=3, clock=lambda: now[0])
    await queue.wait_empty()
    queue.put(b"first", size=5)
    queue.put(b"second", size=6)
    waiter = asyncio.create_task(queue.wait_empty())
    await asyncio.sleep(0)
    assert not waiter.done() and await queue.get() == b"first"
    await asyncio.sleep(0)
    assert not waiter.done() and await queue.get() == b"second"
    await asyncio.wait_for(waiter, 1)
    for reason in ("DENIED", "ROOM_STREAM_OVERFLOW"):
        queue = RoomOutboundQueue[bytes](errors.append, max_age=3, clock=lambda: now[0])
        queue.put(b"private", size=7)
        pending = asyncio.create_task(queue.wait_empty())
        await asyncio.sleep(0)
        if reason == "DENIED":
            queue.close(reason)
        else:
            now[0] += 3
            queue.check_age()
        with pytest.raises(RoomStreamClosed, match=reason):
            await asyncio.wait_for(pending, 1)
        assert not len(queue) and not queue.queued_bytes
    assert errors == ["ROOM_STREAM_OVERFLOW"]


async def test_opening_and_authenticated_limits_release_on_timeout_and_cancellation() -> None:
    slots = RoomStreamCapacity(opening=1, admitted=2, wait_seconds=0.05, per_actor=1, per_tenant=2)

    async def wait() -> None:
        async with slots.opening():
            pytest.fail("Unexpected admission")

    async with slots.opening():
        waiter = asyncio.create_task(wait())
        await asyncio.sleep(0)
        with pytest.raises(RoomStreamBusy) as full:
            await wait()
        assert full.value.status == 503 and slots.waiting_count == 1
        waiter.cancel()
        with suppress(asyncio.CancelledError):
            await waiter
        with pytest.raises(RoomStreamBusy):
            await wait()
    assert slots.opening_count == slots.waiting_count == 0
    tenant, user = uuid4(), uuid4()
    async with slots.actor(tenant, user):
        with pytest.raises(RoomStreamBusy) as personal:
            async with slots.actor(tenant, user):
                pytest.fail("Actor quota bypass")
        assert personal.value.status == 429
        async with slots.actor(tenant, uuid4()):
            with pytest.raises(RoomStreamBusy) as saturated:
                async with slots.actor(tenant, uuid4()):
                    pytest.fail("Tenant quota bypass")
            assert saturated.value.status == 503
            async with slots.actor(uuid4(), user):
                pass


async def test_shared_reader_drops_caller_context_and_fails_closed_on_missing_authority() -> None:
    from contextvars import ContextVar

    caller: ContextVar[str | None] = ContextVar("fixture_request_decision", default=None)

    class Checks(Journal):
        async def check(
            self, _key: RoomStreamKey, members: tuple[RoomStreamMember, ...]
        ) -> dict[UUID, str | None]:
            assert caller.get() is None
            self.checks.append(members)
            return {}

    fixture = Checks(interval=0.01)
    token = caller.set("first-request-only")
    try:
        key = room()
        async with fixture.hub.subscribe(key, user_id=uuid4()) as sub:
            sub.start_after(0)
            sub.outbound.put(b"authorized-earlier", size=18)
            with pytest.raises(RoomStreamClosed, match="AG_UI_READ_UNAVAILABLE"):
                await asyncio.wait_for(sub.next_candidates(), 1)
            assert fixture.checks and sub.member in fixture.checks[0]
            assert len(sub.outbound) == 0 and fixture.hub.stats().subscribers == 0
        async with fixture.hub.subscribe(key, user_id=uuid4()):
            assert len(fixture.listeners) == 1
        assert fixture.hub.active_keys() == ()
    finally:
        caller.reset(token)


async def test_quiet_rooms_batch_missed_wakes_by_tenant_without_rereading_each_journal() -> None:
    j = Journal(interval=0.04, batch_horizons=True)
    first = room()
    peers = [RoomStreamKey(first.tenant_id, first.org_id, uuid4()) for _ in range(25)]
    other = room()
    async with AsyncExitStack() as stack:
        subs = {}
        for key in (*peers, other):
            sub = await stack.enter_async_context(j.hub.subscribe(key, user_id=uuid4()))
            sub.start_after(0)
            subs[key] = sub
        async with asyncio.timeout(2):
            while not (
                any(set(group) == set(peers) for group in j.horizons) and (other,) in j.horizons
            ):
                j.horizon_seen.clear()
                await j.horizon_seen.wait()
        initial = j.hub.stats().journal_reads_total
        await asyncio.sleep(0.10)
        assert j.hub.stats().journal_reads_total == initial
        assert all(len({k.tenant_id for k in group}) == 1 for group in j.horizons)
        j.append(peers[0])
        got = await asyncio.wait_for(subs[peers[0]].next_candidates(), 1)
        assert [r.seq for r in got] == [1]
        assert j.hub.stats().journal_reads_total == initial + 1
    assert j.hub.stats().active_rooms == j.hub.stats().active_db_sections == 0


async def test_replica_shutdown_drops_waiters_and_private_queues_before_returning() -> None:
    j = Journal(interval=1)
    key = room()
    async with j.hub.subscribe(key, user_id=uuid4()) as sub:
        sub.start_after(0)
        sub.outbound.put(b"to discard", size=10)
        await j.hub.close()
        assert not j.listeners and j.hub.active_keys() == ()
        assert len(sub.outbound) == j.hub.stats().active_db_sections == 0
        with pytest.raises(RoomStreamClosed, match="AG_UI_READ_UNAVAILABLE"):
            await sub.next_candidates()
    with pytest.raises(RoomStreamBusy) as unavailable:
        async with j.hub.subscribe(key, user_id=uuid4()):
            pytest.fail("Stopped replica accepted a subscription")
    assert unavailable.value.status == 503


async def test_idle_rooms_schedule_their_next_checks_across_the_poll_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    j = Journal(interval=1)
    delays: dict[Signal, float] = {}
    all_waiting = asyncio.Event()

    async def wait(signal: Signal, seconds: float) -> bool:
        delays[signal] = seconds
        if len(delays) == 10:
            all_waiting.set()
        await signal.flag.wait()
        signal.flag.clear()
        return True

    monkeypatch.setattr("app.services.room_timeline_stream.monotonic", lambda: 42.0)
    monkeypatch.setattr(Signal, "wait", wait)
    async with AsyncExitStack() as stack:
        for i in range(10):
            key = RoomStreamKey(UUID(int=1), UUID(int=2), UUID(int=i + 3))
            await stack.enter_async_context(j.hub.subscribe(key, user_id=uuid4()))
        await asyncio.wait_for(all_waiting.wait(), 1)
        assert all(0 < delay <= j.hub.interval for delay in delays.values())
        assert len(set(delays.values())) > 1


@pytest.mark.real_deadlines
async def test_bulk_frame_checks_yield_without_a_db_slot_and_remain_bounded() -> None:
    assert _INTERACTIVE_HEAD_START_SECONDS < 1
    capacity = RoomStreamCapacity()
    with capacity.private_submission():
        with capacity.private_submission():
            await capacity.before_fanout(1)
            bulk = asyncio.create_task(capacity.before_fanout(50))
            await asyncio.sleep(0)
            assert not bulk.done()
            assert capacity.active_db_sections == 0
        await asyncio.sleep(0)
        assert not bulk.done()
    await asyncio.wait_for(bulk, 30)
    with capacity.private_submission():
        await asyncio.wait_for(capacity.before_fanout(50), 30)
        await asyncio.wait_for(capacity.before_fanout(50), 0.05)


async def test_slow_private_stream_leaves_a_new_head_start_for_a_later_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import room_timeline_stream_capacity as scheduling

    capacity = RoomStreamCapacity()
    monkeypatch.setattr(scheduling, "_INTERACTIVE_HEAD_START_SECONDS", 0)
    with ExitStack() as slow_stream:
        slow_stream.enter_context(capacity.private_submission())
        await capacity.before_fanout(50)
        monkeypatch.setattr(scheduling, "_INTERACTIVE_HEAD_START_SECONDS", 10)
        with capacity.private_submission():
            waiting = asyncio.create_task(capacity.before_fanout(50))
            await asyncio.sleep(0)
            assert not waiting.done()
            slow_stream.close()
            await asyncio.sleep(0)
            assert not waiting.done()
        await asyncio.wait_for(waiting, 1)
