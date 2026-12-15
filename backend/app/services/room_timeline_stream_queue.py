"""A private outbound queue. Only intermediate states of the same assignment can merge."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from uuid import UUID


class RoomStreamClosed(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class _Entry[T]:
    value: T
    size: int
    queued: float
    assignment: UUID | None


class RoomOutboundQueue[T]:
    def __init__(
        self,
        close_reader: Callable[[str], None],
        *,
        max_entries: int = 64,
        max_bytes: int = 256 * 1024,
        max_age: float = 3,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if min(max_entries, max_bytes, max_age) <= 0:
            raise ValueError("Invalid Room outbound queue limits")
        self._entries: deque[_Entry[T]] = deque()
        self._changed = asyncio.Event()
        self._drained = asyncio.Event()
        self._closed: str | None = None
        self._clock = clock
        self._close_reader = close_reader
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._max_age = max_age
        self.queued_bytes = 0

    def __len__(self) -> int:
        return len(self._entries)

    def close(self, code: str) -> None:
        self._closed = self._closed or code
        self._entries.clear()
        self.queued_bytes = 0
        self._changed.set()
        self._drained.set()

    async def wait_empty(self) -> None:
        """Pause the producer without holding a database session."""
        while self._entries:
            self.check_age()
            if self._closed:
                break
            self._drained.clear()
            await self._drained.wait()
        if self._closed:
            raise RoomStreamClosed(self._closed)

    def check_age(self) -> None:
        if self._entries and self._clock() - self._entries[0].queued >= self._max_age:
            self._overflow()

    def _overflow(self) -> None:
        self.close("ROOM_STREAM_OVERFLOW")
        self._close_reader("ROOM_STREAM_OVERFLOW")

    def put(self, value: T, *, size: int, intermediate_assignment: UUID | None = None) -> None:
        """Use the encoded size of the entire group, including its application cursor."""
        if size < 0:
            raise ValueError("Negative Room frame size")
        self.check_age()
        if self._closed:
            raise RoomStreamClosed(self._closed)
        oldest = self._clock()
        if (
            intermediate_assignment is not None
            and self._entries
            and self._entries[-1].assignment == intermediate_assignment
        ):
            replaced = self._entries.pop()
            self.queued_bytes -= replaced.size
            oldest = replaced.queued
        if len(self) >= self._max_entries or self.queued_bytes + size > self._max_bytes:
            self._overflow()
            raise RoomStreamClosed("ROOM_STREAM_OVERFLOW")
        self._entries.append(_Entry(value, size, oldest, intermediate_assignment))
        self.queued_bytes += size
        self._changed.set()

    async def get(self) -> T:
        while True:
            self.check_age()
            if self._closed:
                raise RoomStreamClosed(self._closed)
            if self._entries:
                entry = self._entries.popleft()
                self.queued_bytes -= entry.size
                if not self._entries:
                    self._drained.set()
                return entry.value
            self._changed.clear()
            await self._changed.wait()
