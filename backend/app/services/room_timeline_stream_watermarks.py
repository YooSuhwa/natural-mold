"""Batch idle Room counter probes inside a tenant. The result is only a wake hint."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import batched
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID

from app.services.room_timeline_stream_capacity import RoomStreamCapacity

if TYPE_CHECKING:
    from app.services.room_timeline_stream import RoomStreamKey

type ReadWatermarks = Callable[[tuple[RoomStreamKey, ...]], Awaitable[Mapping[RoomStreamKey, int]]]


@dataclass(slots=True)
class _TenantBatch:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tick: int = -1
    values: dict[RoomStreamKey, int] = field(default_factory=dict)


class RoomWatermarks:
    def __init__(
        self,
        read: ReadWatermarks,
        *,
        capacity: RoomStreamCapacity,
        interval: float,
    ) -> None:
        self._read = read
        self._capacity = capacity
        self._interval = interval
        self._tenants: dict[UUID, _TenantBatch] = {}
        self.batches = 0

    async def after(
        self, key: RoomStreamKey, position: int, active: Callable[[], Sequence[RoomStreamKey]]
    ) -> bool:
        tenant = self._tenants.setdefault(key.tenant_id, _TenantBatch())
        async with tenant.lock:
            tick = int(monotonic() / self._interval)
            if tick != tenant.tick or key not in tenant.values:
                keys = [k for k in active() if k.tenant_id == key.tenant_id]
                refreshed: dict[RoomStreamKey, int] = {}
                for group in batched(keys, 64):
                    async with self._capacity.database():
                        self.batches += 1
                        refreshed.update(await self._read(group))
                tenant.values = refreshed
                tenant.tick = tick
            # Absence/rewind must enter the regular read and authorization paths.
            return tenant.values.get(key) != position

    def forget(self, key: RoomStreamKey, active: Sequence[RoomStreamKey]) -> None:
        if tenant := self._tenants.get(key.tenant_id):
            tenant.values.pop(key, None)
            if all(k.tenant_id != key.tenant_id for k in active):
                self._tenants.pop(key.tenant_id, None)
