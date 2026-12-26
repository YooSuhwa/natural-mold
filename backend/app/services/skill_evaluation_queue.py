from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Final

from app.tenancy.fair_share import fair_index

KINDS: Final = ("answer", "agent")


class SkillEvaluationQueueFull(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SkillEvaluationQueueItem:
    run_id: uuid.UUID
    tenant_id: uuid.UUID | None
    user_id: uuid.UUID
    kind: str = "answer"

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError("invalid evaluation kind")
        if self.kind == "agent" and self.tenant_id is None:
            raise ValueError("agent evaluations require a tenant_id")
        if self.tenant_id is not None and not isinstance(self.tenant_id, uuid.UUID):
            raise TypeError("skill evaluation queue items require a tenant_id (or None)")
        if not isinstance(self.user_id, uuid.UUID):
            raise TypeError("skill evaluation queue items require the requester user_id")


@dataclass(slots=True)
class _QueueLane:
    pending: dict[uuid.UUID, SkillEvaluationQueueItem] = field(default_factory=dict)
    active: set[uuid.UUID] = field(default_factory=set)
    running: Counter[uuid.UUID | None] = field(default_factory=Counter)
    inherited: dict[uuid.UUID, uuid.UUID | None] = field(default_factory=dict)
    deferred: set[uuid.UUID] = field(default_factory=set)
    reserved: int = 0
    refill: bool = False


@dataclass(slots=True)
class SkillEvaluationQueue:
    queue_max_size: int = 100
    _lanes: dict[str, _QueueLane] = field(
        default_factory=lambda: {kind: _QueueLane() for kind in KINDS}, init=False
    )
    _wake: asyncio.Event | None = field(default=None, init=False)

    @property
    def _running(self) -> Counter[uuid.UUID | None]:
        return self._lanes["answer"].running

    def _lane(self, kind: str) -> _QueueLane:
        if kind not in self._lanes:
            raise ValueError("invalid evaluation kind")
        return self._lanes[kind]

    def _room(self, kind: str) -> int:
        lane = self._lane(kind)
        return self.queue_max_size - len(lane.pending) - lane.reserved

    def _notify(self, lane: _QueueLane, *, refill: bool) -> None:
        if refill:
            lane.refill = True
        if self._wake is not None:
            self._wake.set()

    def reserve_slot(self, *, kind: str = "answer") -> None:
        if self._room(kind) <= 0:
            raise SkillEvaluationQueueFull("skill evaluation queue is full")
        self._lane(kind).reserved += 1

    def release_slot(self, *, kind: str = "answer") -> None:
        lane = self._lane(kind)
        if lane.reserved:
            lane.reserved -= 1
            self._notify(lane, refill=True)

    def enqueue(
        self,
        run_id: uuid.UUID,
        *,
        tenant_id: uuid.UUID | None,
        user_id: uuid.UUID,
        reserved: bool = False,
        kind: str = "answer",
    ) -> None:
        item = SkillEvaluationQueueItem(run_id, tenant_id, user_id, kind)
        lane = self._lane(kind)
        if run_id in lane.pending or run_id in lane.active or run_id in lane.inherited:
            if reserved:
                self.release_slot(kind=kind)
            return
        if reserved and lane.reserved:
            lane.reserved -= 1
        elif self._room(kind) <= 0:
            raise SkillEvaluationQueueFull("skill evaluation queue is full")
        lane.pending[run_id] = item
        self._notify(lane, refill=False)

    def discard(self, run_id: uuid.UUID, *, kind: str = "answer") -> None:
        lane = self._lane(kind)
        lane.pending.pop(run_id, None)
        self._notify(lane, refill=True)

    def pop_next(self, *, kind: str = "answer") -> SkillEvaluationQueueItem | None:
        lane = self._lane(kind)
        items = list(lane.pending.values())
        running = lane.running + Counter(lane.inherited.values())
        index = fair_index([item.tenant_id for item in items], running)
        if index < 0:
            return None
        item = lane.pending.pop(items[index].run_id)
        lane.active.add(item.run_id)
        lane.running[item.tenant_id] += 1
        lane.refill = True
        return item

    def finish(self, item: SkillEvaluationQueueItem) -> None:
        lane = self._lane(item.kind)
        if item.run_id not in lane.active:
            return
        lane.active.remove(item.run_id)
        lane.running[item.tenant_id] -= 1
        if not lane.running[item.tenant_id]:
            del lane.running[item.tenant_id]
        self._notify(lane, refill=True)
