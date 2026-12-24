"""apply_now's wall-clock budget (8.6 item 2): a slow store leaves the rows to the worker.

The suite lets every limit of the product last longer (tests/time_limits.py); this one moves the
clock instead of waiting.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.authz import outbox
from app.authz.outbox import OutboxRun, TupleOp, apply_now, enqueue
from app.authz.tuple_types import RelationTuple
from app.models.authz import AuthzOutbox
from tests.conftest import TestSession


class HangingStore:
    """Time runs out only after the store has been asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch

    async def write(self, tuples: Sequence[RelationTuple]) -> None:
        loop = asyncio.get_running_loop()
        clock = loop.time
        self.monkeypatch.setattr(loop, "time", lambda: clock() + 30)
        await asyncio.sleep(3600)

    async def delete(self, tuples: Sequence[RelationTuple]) -> None:
        raise AssertionError("the row only writes")


async def test_a_slow_store_times_out_and_leaves_the_row_pending(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = datetime.now(UTC)
    op = TupleOp("write", RelationTuple.of("user:a", "viewer", "agent:b"))
    async with TestSession() as db:
        ids = await enqueue(db, [op], source_table="test", source_id=uuid.uuid4(), now=now)
        await db.commit()
    store = HangingStore(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=outbox.__name__):
        run = await asyncio.wait_for(apply_now(TestSession, store, ids, now=now), 60)

    assert run == OutboxRun()
    assert [r.getMessage() for r in caplog.records] == ["authz_outbox_immediate_timeout"]
    async with TestSession() as db:
        row = await db.scalar(select(AuthzOutbox).where(AuthzOutbox.id == ids[0]))
    assert row is not None and row.processed_at is None
