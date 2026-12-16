"""One disposable, empty OpenSandbox per personal chat worker.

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
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import select

from app.agent_runtime import goal_sandbox_cleanup_provider as cleanup
from app.agent_runtime import goal_sandbox_provider as provider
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

    def take(self, scope: SandboxScope) -> tuple[UUID, str] | None:
        # Synchronous on the worker loop. Removal and wakeup cannot interleave
        # with another take, expiry or shutdown.
        slot = self.slot
        if (
            slot is None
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
        if not await self.allowed():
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
                    return
            else:
                await self.discard()
        workspace_id = uuid4()
        async with asyncio.timeout(65):
            box = await provider.create_empty(workspace_id, lifetime, standby=True)
            try:
                if (
                    time.monotonic() < deadline
                    and profile == goal_sandbox_provider_fingerprint()
                    and await self.allowed()
                ):
                    self.slot = Standby(workspace_id, box.id, profile, deadline)
                    logger.info("goal_sandbox_standby ready workspace=%s", workspace_id)
                else:
                    await cleanup.delete(workspace_id, box.id)
            finally:
                await box.close()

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


def enabled() -> bool:
    return settings.personal_docker and settings.goal_sandbox_warm_pool_enabled


_pool: WarmPool | None = None


async def maintain(session: Callable[[], AsyncSession]) -> None:
    global _pool
    _pool = WarmPool(session)
    try:
        await _pool.run()
    finally:
        _pool = None


def take(scope: SandboxScope) -> tuple[UUID, str] | None:
    return _pool.take(scope) if _pool is not None else None
