"""Disposable OpenSandbox slots for the personal chat worker.

An idle UUID is only a provider tag. A conversation owns it only after the
writer lease commits. Never put a consumed ID back, even on rollback.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import select

from app import sandbox_controls
from app.agent_runtime import goal_sandbox_cleanup_provider as cleanup
from app.agent_runtime import goal_sandbox_provider as provider
from app.agent_runtime.skill_sandbox import at_capacity
from app.config import settings
from app.models.organization import Organization
from app.services.goal_sandbox_policy import workspace_allowed
from app.services.goal_sandbox_profile import goal_sandbox_provider_fingerprint

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.goal_sandbox_leases import SandboxScope

logger = logging.getLogger(__name__)
_POLL = 5
_LIFETIME = 180
_MARGIN = 20


@dataclass(frozen=True)
class Standby:
    workspace_id: UUID
    provider_id: str
    profile: str
    deadline: float


class WarmPool:
    def __init__(self, session: Callable[[], AsyncSession]) -> None:
        self.session = session
        self.slot: Standby | None = None
        self.wake = asyncio.Event()
        self.last_activity = time.monotonic()
        self.retry_after = 0.0

    def idle(self) -> bool:
        policy = sandbox_controls.override()
        seconds = policy.warm_idle if policy else settings.goal_sandbox_warm_pool_idle_seconds
        return time.monotonic() - self.last_activity >= seconds

    def record_activity(self) -> None:
        if self.idle():
            # The next maintenance tick may not yet have withdrawn the old slot.
            if self.slot is not None:
                self.slot = replace(self.slot, deadline=0)
            self.retry_after = 0.0
            self.wake.set()
        self.last_activity = time.monotonic()

    def take(self, scope: SandboxScope) -> tuple[UUID, str] | None:
        # Synchronous on the worker loop. Removal and wakeup cannot interleave
        # with another take, expiry or shutdown.
        slot = self.slot
        if (
            slot is None
            or self.idle()
            or not enabled()
            or slot.profile != scope.image
            or slot.deadline <= time.monotonic()
        ):
            return None
        self.slot = None
        self.wake.set()
        return slot.workspace_id, slot.provider_id

    async def allowed(self) -> bool:
        if not enabled():
            return False
        async with self.session() as db:
            orgs = await db.scalars(
                select(Organization).where(Organization.is_default, Organization.status == "active")
            )
            for org in orgs:
                if await workspace_allowed(db, org):
                    return True
        return False

    async def discard(self) -> None:
        slot, self.slot = self.slot, None
        if slot is not None:
            try:
                async with asyncio.timeout(10):
                    await cleanup.delete(slot.workspace_id, slot.provider_id)
            except Exception as exc:
                logger.warning("Standby expires at provider: %s", type(exc).__name__)

    async def refresh(self) -> None:
        if self.idle() or not await self.allowed():
            await self.discard()
            return
        profile = goal_sandbox_provider_fingerprint()
        now = time.monotonic()
        lifetime = timedelta(seconds=_LIFETIME)
        deadline = now + _LIFETIME - _MARGIN
        slot = self.slot
        if slot is not None:
            if slot.profile == profile and now < slot.deadline:
                if slot.deadline - now > 40:
                    return
                # Withdraw during renewal. No late renewal may shorten the
                # lifetime of a workspace already handed to a conversation.
                self.slot = None
                try:
                    async with asyncio.timeout(10):
                        renewed = await cleanup.renew_standby(
                            slot.workspace_id, slot.provider_id, lifetime
                        )
                except BaseException:
                    self.slot = slot
                    raise
                if renewed:
                    self.slot = replace(slot, deadline=deadline)
                    if self.idle():
                        await self.discard()
                    return
            else:
                await self.discard()
        if self.idle() or time.monotonic() < self.retry_after:
            return
        workspace_id = uuid4()
        async with asyncio.timeout(65):
            try:
                box = await provider.create_empty(workspace_id, lifetime, standby=True)
            except Exception as exc:
                if not at_capacity(exc):
                    raise
                self.retry_after = time.monotonic() + 30
                logger.info("goal_sandbox_standby deferred at capacity")
                return
            try:
                if (
                    time.monotonic() < deadline
                    and profile == goal_sandbox_provider_fingerprint()
                    and await self.allowed()
                    and not self.idle()
                ):
                    self.slot = Standby(workspace_id, box.id, profile, deadline)
                    logger.info("goal_sandbox_standby ready workspace=%s", workspace_id)
                else:
                    await cleanup.delete(workspace_id, box.id)
            finally:
                await box.close()


def enabled() -> bool:
    if not settings.personal_docker or not settings.goal_sandbox_warm_pool_enabled:
        return False
    policy = sandbox_controls.override()
    return policy is None or policy.target > 0


class WorkerPool:
    """Keep the target per worker, with a single, serialized replenishment loop."""

    def __init__(self, session: Callable[[], AsyncSession]) -> None:
        self.session = session
        self.slots: list[WarmPool] = []
        self.wake = asyncio.Event()
        self.last_activity = time.monotonic()
        self.revision = -1
        self.resumed = 0
        self.suspended = False

    def take(self, scope: SandboxScope) -> tuple[UUID, str] | None:
        # Fence stale or cleared slots even between maintenance ticks.
        try:
            if sandbox_controls.read().revision != self.revision:
                self.wake.set()
                return None
        except (OSError, ValueError):
            return None
        for slot in self.slots:
            if result := slot.take(scope):
                return result
        return None

    @property
    def _ack(self) -> Path:
        # This volume is writable by workers. The policy volume remains read-only.
        return Path(settings.data_root) / ".sandbox-pool-resumed"

    def _awaiting_use(self, generation: int) -> bool:
        if generation == self.resumed:
            return False
        try:
            if self._ack.read_text(encoding="ascii") == str(generation):
                self.resumed = generation
                return False
        except FileNotFoundError:
            pass
        return True

    def record_activity(self) -> None:
        try:
            generation = sandbox_controls.read().cleared
            if generation and generation != self.resumed:
                # A command may arrive before the first tick after a clear.
                marker = self._ack
                temp = marker.with_suffix(f".{uuid4()}.tmp")
                try:
                    temp.write_text(str(generation), encoding="ascii")
                    temp.replace(marker)
                finally:
                    temp.unlink(missing_ok=True)
                self.resumed = generation
        except (OSError, ValueError) as exc:
            logger.warning("Could not persist standby activation: %s", type(exc).__name__)
            return
        if self.suspended:
            self.suspended = False
            self.wake.set()
        self.record_completion()

    def record_completion(self) -> None:
        # A run opened before a clear cannot acknowledge that clear on its way out.
        self.last_activity = time.monotonic()
        for slot in self.slots:
            slot.record_activity()

    async def discard(self) -> None:
        while self.slots:
            await self.slots.pop().discard()

    async def refresh(self) -> None:
        doc = sandbox_controls.read()
        policy = sandbox_controls.effective(doc)
        if self.revision != doc.revision:
            # Withdraw the old generation before yielding. This also enforces
            # a tighter project-wide cap without guessing how many are owned.
            await self.discard()
            self.suspended = self._awaiting_use(doc.cleared)
            self.revision = doc.revision
            if not self.suspended:
                self.last_activity = time.monotonic()
        if self.suspended or time.monotonic() - self.last_activity >= policy.warm_idle:
            await self.discard()
            self.suspended = True
            return
        while len(self.slots) < policy.target:
            slot = WarmPool(self.session)
            slot.wake = self.wake
            slot.last_activity = self.last_activity
            self.slots.append(slot)
        for slot in self.slots:
            if sandbox_controls.read().revision != self.revision:
                self.wake.set()
                return
            await slot.refresh()

    async def run(self) -> None:
        try:
            while True:
                self.wake.clear()
                try:
                    await self.refresh()
                except Exception as exc:
                    logger.warning("Standby unavailable: %s", type(exc).__name__)
                    await self.discard()
                try:
                    async with asyncio.timeout(_POLL):
                        await self.wake.wait()
                except TimeoutError:
                    pass
        finally:
            await self.discard()


_pool: WorkerPool | None = None


async def maintain(session: Callable[[], AsyncSession]) -> None:
    global _pool
    _pool = WorkerPool(session)
    try:
        await _pool.run()
    finally:
        _pool = None


def record_activity() -> None:
    if _pool is not None:
        _pool.record_activity()


def record_completion() -> None:
    if _pool is not None:
        _pool.record_completion()


def take(scope: SandboxScope) -> tuple[UUID, str] | None:
    return _pool.take(scope) if _pool is not None else None
