"""Daily spend writer. Queue slots only accelerate settlement of durable events.

See NOTICES.md for the original batching reference. The terminal collector instead
writes receipts and totals in the transaction that commits the run output.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date as date_type
from decimal import Decimal
from pathlib import Path

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.services import spend_journal
from app.services.spend_events import pending, pending_tenants, record_failure, stage
from app.services.spend_flush import flush_by_tenant

logger = logging.getLogger(__name__)


@dataclass
class SpendEntry:
    """Single accounting event produced by :class:`SpendHook`.

    Missing target IDs skip that axis at flush time. A model charge may settle
    after account erasure, and a model preview may have no agent.
    """

    date: date_type
    user_id: uuid.UUID | None
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    agent_id: uuid.UUID | None = None
    model_id: uuid.UUID | None = None
    request_count: int = 1
    org_id: uuid.UUID | None = None
    tenant_id: uuid.UUID = field(kw_only=True)
    event_id: uuid.UUID = field(kw_only=True, default_factory=uuid.uuid4)

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, uuid.UUID):
            raise TypeError("spend entries require a tenant_id")


_terminal_spend: ContextVar[tuple[uuid.UUID, list[SpendEntry], ExitStack] | None] = ContextVar(
    "terminal_spend", default=None
)


@contextmanager
def collect_run_spend(tenant_id: uuid.UUID, entries: list[SpendEntry]) -> Iterator[None]:
    """The streaming owner commits its company's hook charges with its terminal output."""
    with ExitStack() as owner:
        token = _terminal_spend.set((tenant_id, entries, owner))
        try:
            yield
        finally:
            _terminal_spend.reset(token)


class DailySpendUpdateQueue:
    """In-process buffer + background drainer for spend aggregates.

    Lifecycle is owned by the FastAPI app (``main.py`` lifespan). One queue
    handles all three axes — splitting by axis would force the producer to
    enqueue three times per call.
    """

    def __init__(
        self,
        flush_interval_sec: float = 5.0,
        batch_size: int = 100,
        max_queue_size: int = 10_000,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self._flush_interval = flush_interval_sec
        self._batch_size = batch_size
        self._max_queue_size = max_queue_size
        self.journal_dir: Path | None = None
        self.replica_dir: Path | None = None
        self._queue: asyncio.Queue[SpendEntry] | None = None
        self._task: asyncio.Task[None] | None = None
        self._session_factory: Callable[[], AsyncSession] | None = None

    def _stores(self) -> tuple[Path, ...]:
        return tuple(dict.fromkeys(p for p in (self.journal_dir, self.replica_dir) if p))

    async def retain(self, entry: SpendEntry, owner: ExitStack) -> list[spend_journal.Ticket]:
        """Both copies stay locked until the owner exits, including on partial failure."""
        collector = _terminal_spend.get()
        if collector is not None:
            if entry.tenant_id != collector[0]:
                raise ValueError("spend outside the terminal owner's company")
            owner = collector[2]
        tickets = []
        for root in self._stores():
            try:
                ticket = await asyncio.to_thread(spend_journal.save, root, entry)
            except Exception as exc:
                logger.error(
                    "spend journal unavailable event_id=%s store=%s error=%s",
                    entry.event_id,
                    "primary" if root == self.journal_dir else "replica",
                    type(exc).__name__,
                )
                continue
            owner.callback(ticket.file.close)
            tickets.append(ticket)
        return tickets

    async def add(self, entry: SpendEntry) -> None:
        """Acknowledge only after durable storage or transfer to the terminal owner."""
        collector = _terminal_spend.get()
        if collector is not None:
            if entry.tenant_id != collector[0]:
                raise ValueError("spend outside the terminal owner's company")
            await self.retain(entry, collector[2])
            collector[1].append(entry)
            return

        with ExitStack() as owner:
            tickets = await self.retain(entry, owner)
            await self._stage(entry)
            for ticket in tickets:
                try:
                    ticket.acknowledge()
                except OSError as exc:
                    # Database custody is established. A later replay can remove the copy.
                    logger.warning("spend journal cleanup pending error=%s", type(exc).__name__)
        try:
            self._ensure_queue().put_nowait(entry)
        except asyncio.QueueFull:
            logger.warning("spend queue is full; event saved for recovery")

    async def _stage(self, entry: SpendEntry) -> None:
        try:
            await stage(entry, self._session_factory)
        except (ConnectionError, DBAPIError) as exc:
            if isinstance(exc, DBAPIError) and not exc.connection_invalidated:
                raise
            # The server may have committed before the disconnect. A fresh
            # transaction can safely present the same event, even for a
            # prepared invocation with no subsequent terminal callback.
            logger.warning("spend connection lost event_id=%s", entry.event_id)
            await stage(entry, self._session_factory)

    async def recover(self) -> None:
        """One bounded pass per company, including after an unclean process exit."""
        for root in self._stores():
            try:
                await spend_journal.replay(root, self._stage, self._batch_size)
            except Exception as exc:
                logger.error("spend journal scan failed error=%s", type(exc).__name__)
        for tenant in await pending_tenants(self._session_factory):
            try:
                entries = await pending(tenant, self._session_factory, self._batch_size)
                if not entries:
                    continue
                try:
                    await self._flush_batch(entries)
                except Exception:
                    for entry in entries:
                        if len(entries) > 1:
                            with contextlib.suppress(Exception):
                                await self._flush_batch([entry])
                                continue
                        await record_failure(entry, self._session_factory)
            except Exception as exc:
                logger.warning(
                    "spend recovery pending tenant_id=%s error=%s", tenant, type(exc).__name__
                )

    async def start(self) -> None:
        """Begin the background drain loop. Idempotent."""

        if self._task is not None and not self._task.done():
            return
        if self is spend_queue:
            self.journal_dir = self.journal_dir or Path(settings.data_root) / ".spend-journal"
            if settings.spend_journal_replica_dir:
                self.replica_dir = Path(settings.spend_journal_replica_dir)
            elif settings.app_env == "production":
                logger.warning("spend journal has no independent replica configured")
        if self.journal_dir is not None and self.replica_dir is not None:
            primary = self.journal_dir.resolve()
            replica = self.replica_dir.resolve()
            if primary.is_relative_to(replica) or replica.is_relative_to(primary):
                raise ValueError("spend journals require separate directories")
        self._ensure_queue()
        self._task = asyncio.create_task(self._loop(), name="spend_writer_loop")
        logger.info(
            "spend writer started (flush_interval=%.1fs batch=%d)",
            self._flush_interval,
            self._batch_size,
        )

    async def stop(self) -> None:
        """Finish queued and in-flight database writes before stopping the consumer."""

        task = self._task
        if task is not None:
            if not task.done():
                await self._ensure_queue().join()
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            self._task = None
        try:
            await self._flush_remaining()
        except Exception as exc:
            logger.warning("final spend flush raised error=%s", type(exc).__name__)
        try:
            await self.recover()
        except Exception as exc:
            logger.warning("spend recovery scan failed error=%s", type(exc).__name__)
        if self._queue is not None and self._queue.empty():
            self._queue = None
        logger.info("spend writer stopped")

    def _ensure_queue(self) -> asyncio.Queue[SpendEntry]:
        if self._queue is None:
            asyncio.get_running_loop()
            self._queue = asyncio.Queue(maxsize=self._max_queue_size)
        return self._queue

    async def _loop(self) -> None:
        """Drain the queue in batches until ``stop`` is requested."""

        assert self._queue is not None  # noqa: S101 — start() creates the queue before _loop (type narrowing)
        clock = asyncio.get_running_loop().time
        scan_at = 0.0
        while True:
            if clock() >= scan_at:
                try:
                    await self.recover()
                except Exception as exc:
                    logger.warning("spend recovery scan failed error=%s", type(exc).__name__)
                scan_at = clock() + self._flush_interval
            entries: list[SpendEntry] = []
            try:
                first = await asyncio.wait_for(
                    self._queue.get(), timeout=max(0.001, scan_at - clock())
                )
                entries.append(first)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            while len(entries) < self._batch_size:
                try:
                    entries.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break

            try:
                await self._flush_dequeued(entries)
            except Exception as exc:
                logger.warning("spend batch flush raised error=%s", type(exc).__name__)

    async def _flush_remaining(self) -> None:
        """Keep SQL statements bounded even when no consumer was running."""
        if self._queue is None:
            return
        while not self._queue.empty():
            entries = [
                self._queue.get_nowait() for _ in range(min(self._batch_size, self._queue.qsize()))
            ]
            try:
                await self._flush_dequeued(entries)
            except Exception as exc:
                logger.warning("spend batch flush raised error=%s", type(exc).__name__)

    async def _flush_dequeued(self, entries: list[SpendEntry]) -> None:
        """Signal completion after the database finishes with every dequeued entry."""
        queue = self._ensure_queue()
        try:
            await self._flush_batch(entries)
        finally:
            for _ in entries:
                queue.task_done()

    async def _flush_batch(self, entries: list[SpendEntry]) -> None:
        """UPSERT a batch into the three aggregate tables, one company at a time."""

        if entries:
            await flush_by_tenant(entries, self._session_factory)


spend_queue = DailySpendUpdateQueue()


__all__ = ["DailySpendUpdateQueue", "SpendEntry", "spend_queue"]
