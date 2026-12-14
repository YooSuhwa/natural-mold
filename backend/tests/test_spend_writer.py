"""Unit tests for ``app.services.spend_writer.DailySpendUpdateQueue``.

The queue is exercised against the in-memory aiosqlite DB so we don't need
PostgreSQL — the dialect-aware UPSERT path is hit through the SQLite branch
of ``_upsert``. A separate Postgres round-trip is covered by
``test_migration_m21.py``.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date as date_type
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.models.daily_spend_agent import DailySpendAgent
from app.models.daily_spend_model import DailySpendModel
from app.models.daily_spend_user import DailySpendUser
from app.services.spend_writer import (
    DailySpendUpdateQueue,
    SpendEntry,
)
from tests.conftest import TestSession

ORG_ID = uuid.uuid4()
TENANT_ID = uuid.uuid4()


@pytest.fixture
def queue() -> DailySpendUpdateQueue:
    """Fresh queue per test, wired to the test session factory."""

    q = DailySpendUpdateQueue(flush_interval_sec=0.1, batch_size=50, max_queue_size=1000)
    q._session_factory = TestSession
    return q


def _entry(
    user_id: uuid.UUID,
    *,
    agent_id: uuid.UUID | None = None,
    model_id: uuid.UUID | None = None,
    tokens_in: int = 100,
    tokens_out: int = 50,
    cost: str = "0.0010",
    the_date: date_type | None = None,
) -> SpendEntry:
    return SpendEntry(
        date=the_date or date_type.today(),
        user_id=user_id,
        agent_id=agent_id,
        model_id=model_id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=Decimal(cost),
        org_id=ORG_ID,
        tenant_id=TENANT_ID,
    )


@pytest.mark.asyncio
async def test_flush_writes_to_all_three_axes(queue: DailySpendUpdateQueue) -> None:
    user_id = uuid.uuid4()
    agent_id = uuid.uuid4()
    model_id = uuid.uuid4()

    entries = [
        _entry(user_id, agent_id=agent_id, model_id=model_id, tokens_in=10, tokens_out=5),
        _entry(user_id, agent_id=agent_id, model_id=model_id, tokens_in=20, tokens_out=15),
    ]
    await queue._flush_batch(entries)

    async with TestSession() as db:
        user_rows = (await db.execute(select(DailySpendUser))).scalars().all()
        assert len(user_rows) == 1
        assert user_rows[0].total_tokens_in == 30
        assert user_rows[0].total_tokens_out == 20

        agent_rows = (await db.execute(select(DailySpendAgent))).scalars().all()
        assert len(agent_rows) == 1
        assert agent_rows[0].request_count == 2

        model_rows = (await db.execute(select(DailySpendModel))).scalars().all()
        assert len(model_rows) == 1


@pytest.mark.asyncio
async def test_on_conflict_accumulates_existing_row(queue: DailySpendUpdateQueue) -> None:
    user_id = uuid.uuid4()
    today = date_type.today()

    await queue._flush_batch(
        [_entry(user_id, tokens_in=100, tokens_out=50, cost="0.0050", the_date=today)]
    )
    await queue._flush_batch(
        [_entry(user_id, tokens_in=200, tokens_out=100, cost="0.0100", the_date=today)]
    )

    async with TestSession() as db:
        rows = (await db.execute(select(DailySpendUser))).scalars().all()
        assert len(rows) == 1
        assert rows[0].total_tokens_in == 300
        assert rows[0].total_tokens_out == 150
        assert rows[0].total_cost_usd == Decimal("0.0150")
        assert rows[0].request_count == 2


@pytest.mark.asyncio
async def test_skips_axis_when_target_id_missing(queue: DailySpendUpdateQueue) -> None:
    """User axis always rolls up; agent / model axes need explicit ids."""

    user_id = uuid.uuid4()
    await queue._flush_batch([_entry(user_id, agent_id=None, model_id=None)])

    async with TestSession() as db:
        assert (await db.execute(select(DailySpendUser))).scalars().all()
        assert not (await db.execute(select(DailySpendAgent))).scalars().all()
        assert not (await db.execute(select(DailySpendModel))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_loop_flushes_after_interval(queue: DailySpendUpdateQueue) -> None:
    """Background drain task fires within ~flush_interval seconds."""

    user_id = uuid.uuid4()
    await queue.start()
    try:
        await queue.add(_entry(user_id))
        for _ in range(15):
            async with TestSession() as db:
                rows = (await db.execute(select(DailySpendUser))).scalars().all()
                if rows:
                    assert rows[0].total_tokens_in == 100
                    return
            await asyncio.sleep(0.1)
        pytest.fail("queue never drained within timeout")
    finally:
        await queue.stop()


@pytest.mark.asyncio
@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_stop_drains_remaining_entries(queue: DailySpendUpdateQueue) -> None:
    """``stop`` flushes whatever is buffered before cancelling the task."""

    user_id = uuid.uuid4()
    queue._flush_interval = 30.0
    await queue.start()
    try:
        for _ in range(5):
            await queue.add(_entry(user_id, tokens_in=1, tokens_out=1, cost="0.0001"))
        await asyncio.sleep(0.05)
    finally:
        await queue.stop()

    async with TestSession() as db:
        rows = (await db.execute(select(DailySpendUser))).scalars().all()
        assert len(rows) == 1
        assert rows[0].total_tokens_in == 5
        assert rows[0].request_count == 5


@pytest.mark.asyncio
async def test_saturated_queue_recovers_every_durable_entry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    queue = DailySpendUpdateQueue(max_queue_size=1)
    queue._session_factory = TestSession
    accepted, deferred = uuid.uuid4(), uuid.uuid4()
    await queue.add(_entry(accepted))
    await queue.add(_entry(deferred))
    await queue.stop()
    async with TestSession() as db:
        assert set(await db.scalars(select(DailySpendUser.user_id))) == {accepted, deferred}
    assert "spend queue is full" in caplog.text


@pytest.mark.asyncio
@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_failed_batch_rolls_back_all_axes_and_recovers(
    queue: DailySpendUpdateQueue, caplog: pytest.LogCaptureFixture
) -> None:
    async with TestSession() as db:
        await db.execute(
            text(
                "CREATE TRIGGER fail_agent_charge BEFORE INSERT ON daily_spend_agent "
                "BEGIN SELECT RAISE(ABORT, 'simulated database failure'); END"
            )
        )
        await db.commit()
    try:
        await queue.start()
        await queue.add(_entry(uuid.uuid4(), agent_id=uuid.uuid4()))
        await asyncio.wait_for(queue.stop(), 5)
        async with TestSession() as db:
            assert await db.scalar(select(DailySpendUser.id)) is None
            assert await db.scalar(select(DailySpendAgent.id)) is None
        assert "spend batch flush raised" in caplog.text
    finally:
        async with TestSession() as db:
            await db.execute(text("DROP TRIGGER fail_agent_charge"))
            await db.commit()
    await queue.recover()
    await queue.recover()
    async with TestSession() as db:
        assert await db.scalar(select(DailySpendUser.request_count)) == 1
        assert await db.scalar(select(DailySpendAgent.request_count)) == 1


@pytest.mark.asyncio
async def test_distinct_dates_create_separate_rows(queue: DailySpendUpdateQueue) -> None:
    user_id = uuid.uuid4()
    today = date_type.today()
    yesterday = today - timedelta(days=1)

    await queue._flush_batch(
        [
            _entry(user_id, the_date=yesterday, tokens_in=10, tokens_out=5),
            _entry(user_id, the_date=today, tokens_in=20, tokens_out=10),
        ]
    )

    async with TestSession() as db:
        rows = (await db.execute(select(DailySpendUser))).scalars().all()
        assert len(rows) == 2


@pytest.mark.asyncio
async def test_decimal_cost_precision_preserved(queue: DailySpendUpdateQueue) -> None:
    user_id = uuid.uuid4()
    await queue._flush_batch(
        [
            _entry(user_id, cost="0.00000037"),
            _entry(user_id, cost="0.00000063"),
        ]
    )
    async with TestSession() as db:
        rows = (await db.execute(select(DailySpendUser))).scalars().all()
        assert len(rows) == 1
        assert rows[0].total_cost_usd == Decimal("0.00000100")


@pytest.mark.asyncio
async def test_stop_waits_for_an_in_flight_database_write(
    queue: DailySpendUpdateQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    flush = queue._flush_batch
    user_id = uuid.uuid4()

    async def slow_flush(entries: list[SpendEntry]) -> None:
        started.set()
        await release.wait()
        await flush(entries)

    monkeypatch.setattr(queue, "_flush_batch", slow_flush)
    await queue.start()
    await queue.add(_entry(user_id))
    await asyncio.wait_for(started.wait(), 5)
    stopping = asyncio.create_task(queue.stop())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(stopping, 5)

    async with TestSession() as db:
        row = await db.scalar(select(DailySpendUser).where(DailySpendUser.user_id == user_id))
        assert row is not None and row.request_count == 1
