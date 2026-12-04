"""Replica-local admission and database capacity shared by Room reads."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from uuid import UUID

_INTERACTIVE_HEAD_START_SECONDS = 0.4


class RoomStreamBusy(Exception):
    retry_after_seconds = 1

    def __init__(self, status: int = 503) -> None:
        self.status = status
        super().__init__("room_stream_busy")


class RoomStreamCapacity:
    def __init__(
        self,
        *,
        db_slots: int = 6,
        opening: int = 4,
        admitted: int = 100,
        per_actor: int = 2,
        per_tenant: int = 3,
        wait_seconds: float = 4.0,
    ) -> None:
        if (
            min(db_slots, opening, per_actor, per_tenant) < 1
            or admitted < opening
            or wait_seconds <= 0
        ):
            raise ValueError("Invalid Room admission limits")
        self._private_submissions = 0
        self._private_deadline = 0.0
        self._private_idle = asyncio.Event()
        self._private_idle.set()
        self._db = asyncio.Semaphore(db_slots)
        self._opening = asyncio.Semaphore(opening)
        self._admitted = admitted
        self._per_actor, self._per_tenant = per_actor, per_tenant
        self._users: Counter[tuple[UUID, UUID]] = Counter()
        self._tenants: Counter[UUID] = Counter()
        self._wait_seconds = wait_seconds
        self.active_db_sections = self.opening_count = self.waiting_count = 0

    @contextmanager
    def private_submission(self) -> Iterator[None]:
        """Give the opening of an authenticated chat stream one bounded turn."""
        now = asyncio.get_running_loop().time()
        if not self._private_submissions or now >= self._private_deadline:
            self._private_deadline = now + _INTERACTIVE_HEAD_START_SECONDS
            self._private_submissions = 0
            self._private_idle = asyncio.Event()
        burst = self._private_idle
        self._private_submissions += 1
        try:
            yield
        finally:
            # A previous stream can finish while a newer burst is still starting.
            if burst is self._private_idle:
                self._private_submissions -= 1
                if not self._private_submissions:
                    burst.set()

    async def before_fanout(self, readers: int) -> None:
        # Defer bulk work before acquiring a DB slot or making any permission decision.
        # An overlapping burst gets one head start. A slow submission must not
        # charge that delay again for every subsequent frame.
        if (
            readers >= 8
            and self._private_submissions
            and asyncio.get_running_loop().time() < self._private_deadline
        ):
            try:
                async with asyncio.timeout_at(self._private_deadline):
                    await self._private_idle.wait()
            except TimeoutError:
                pass

    @asynccontextmanager
    async def database(self) -> AsyncIterator[None]:
        async with self._db:
            self.active_db_sections += 1
            try:
                yield
            finally:
                self.active_db_sections -= 1

    @asynccontextmanager
    async def opening(self) -> AsyncIterator[None]:
        """Bound unknown clients before authentication opens its first database session."""
        if self.opening_count + self.waiting_count >= self._admitted:
            raise RoomStreamBusy()
        self.waiting_count += 1
        try:
            try:
                async with asyncio.timeout(self._wait_seconds):
                    await self._opening.acquire()
            except TimeoutError:
                raise RoomStreamBusy() from None
        finally:
            self.waiting_count -= 1
        self.opening_count += 1
        try:
            yield
        finally:
            self.opening_count -= 1
            self._opening.release()

    @asynccontextmanager
    async def actor(self, tenant_id: UUID, user_id: UUID) -> AsyncIterator[None]:
        """After authentication, leave an opening for a competing tenant and user."""
        user = tenant_id, user_id
        if self._users[user] >= self._per_actor:
            raise RoomStreamBusy(429)
        if self._tenants[tenant_id] >= self._per_tenant:
            raise RoomStreamBusy()
        self._users[user] += 1
        self._tenants[tenant_id] += 1
        try:
            yield
        finally:
            self._users[user] -= 1
            self._tenants[tenant_id] -= 1
            if not self._users[user]:
                del self._users[user]
            if not self._tenants[tenant_id]:
                del self._tenants[tenant_id]
