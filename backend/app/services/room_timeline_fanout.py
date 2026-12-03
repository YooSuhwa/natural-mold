"""Coalesce concurrent projections of the same public Room journal page.

Only a recipient's outbound queue retains its projection. The key reader never holds a
body, and a later read always resolves the source again against committed data.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from contextvars import Context
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select

from app.agent_runtime.run_secrets import get_run_secrets
from app.database import SessionTenant, tenant_session
from app.models.room_journal import RoomEvent
from app.services.room_timeline_audience import RoomTimelineAudience
from app.services.room_timeline_observation import OutgoingGroup, encode_group
from app.services.room_timeline_stream import RoomEventRef, RoomStreamKey, RoomTimelineSubscription
from app.services.room_timeline_stream_queue import RoomStreamClosed

if TYPE_CHECKING:
    from app.authz.org_context import OrgContext
    from app.services.room_timeline_scope import RoomTimelineScope
    from app.services.room_timeline_stream_capacity import RoomStreamCapacity


@dataclass(slots=True)
class _Reader:
    sub: RoomTimelineSubscription[OutgoingGroup]
    actor: OrgContext
    scope: RoomTimelineScope
    finished: asyncio.Future[bool | None]


@dataclass(slots=True)
class _Batch:
    readers: list[_Reader] = field(default_factory=list)
    task: asyncio.Task[None] | None = None


type _PageKey = tuple[RoomStreamKey, tuple[UUID, ...]]


class RoomPublicPostFanout:
    def __init__(self, capacity: RoomStreamCapacity, audience: RoomTimelineAudience) -> None:
        self._capacity = capacity
        self._audience = audience
        self._pending: dict[_PageKey, _Batch] = {}
        self.verified_pages = self.recipient_projections = self.max_batch_readers = 0

    async def try_project(
        self,
        key: RoomStreamKey,
        refs: Sequence[RoomEventRef],
        sub: RoomTimelineSubscription[OutgoingGroup],
        actor: OrgContext,
        scope: RoomTimelineScope,
    ) -> bool | None:
        """Return whether frames were queued, or None when recipient projection is required."""
        if scope.assignment_id is not None or get_run_secrets():
            return None
        page_key = key, tuple(ref.event_id for ref in refs)
        batch = self._pending.setdefault(page_key, _Batch())
        reader = _Reader(sub, actor, scope, asyncio.get_running_loop().create_future())
        batch.readers.append(reader)
        if batch.task is None:
            batch.task = asyncio.create_task(self._flush(page_key, batch), context=Context())
        if len(batch.readers) >= 64:
            self._pending.pop(page_key, None)
        try:
            return await reader.finished
        finally:
            if all(entry.finished.done() for entry in batch.readers) and not batch.task.done():
                batch.task.cancel()
                await asyncio.gather(batch.task, return_exceptions=True)

    async def _flush(self, page_key: _PageKey, batch: _Batch) -> None:
        try:
            # Only currently waiting authorized readers share work. No positive cache is kept.
            await asyncio.sleep(0.012)
            if self._pending.get(page_key) is batch:
                self._pending.pop(page_key)
            readers = [entry for entry in batch.readers if not entry.finished.done()]
            if readers:
                await self._project(page_key, readers)
        except Exception:  # noqa: BLE001 -- retry through the ordinary per-recipient verifier
            logging.getLogger(__name__).warning("Room public batch requires recipient verification")
        finally:
            if self._pending.get(page_key) is batch:
                self._pending.pop(page_key)
            for entry in batch.readers:
                if not entry.finished.done():
                    entry.finished.set_result(None)

    async def _project(self, page_key: _PageKey, readers: list[_Reader]) -> None:
        from app.services.room_timeline_projection import project_common_public_posts

        key, event_ids = page_key
        # Only keys/identities are grouped before authorization. A subsequent page
        # always receives a newly computed decision and another final egress check.
        decisions = await asyncio.gather(
            *(self._audience.for_frame(key, reader.sub.member) for reader in readers)
        )
        permitted = []
        for reader, denial in zip(readers, decisions, strict=True):
            if reader.finished.done():
                continue
            if denial:
                reader.sub.close(denial)
                reader.finished.set_result(False)
            else:
                permitted.append(reader)
        readers = permitted
        if not readers:
            return
        e = RoomEvent
        async with self._capacity.database(), tenant_session(SessionTenant(key.tenant_id)) as db:
            # No private candidate row enters the shared rendition step.
            events = (
                await db.scalars(
                    select(e)
                    .where(
                        e.tenant_id == key.tenant_id,
                        e.org_id == key.org_id,
                        e.room_id == key.room_id,
                        e.id.in_(event_ids),
                        e.audience == "room",
                        e.recipient_user_id.is_(None),
                        e.kind == "message.posted",
                        e.message_version == 1,
                        e.assignment_id.is_(None),
                    )
                    .order_by(e.seq)
                )
            ).all()
            if len(events) != len(event_ids):
                return
            projections = await project_common_public_posts(
                db, events, [(reader.actor, reader.scope) for reader in readers]
            )
        if any(
            event.id not in projections or len(projections[event.id]) != len(readers)
            for event in events
        ):
            return
        self.verified_pages += 1
        self.max_batch_readers = max(self.max_batch_readers, len(readers))
        for i, reader in enumerate(readers):
            if reader.finished.done():
                continue
            try:
                reader.sub.ensure_open()
                groups = [
                    encode_group(reader.actor, reader.scope, event, projections[event.id][i])
                    for event in events
                ]
                for group in groups:
                    if group is not None:
                        reader.sub.outbound.put(group, size=group.size)
                        self.recipient_projections += 1
                reader.finished.set_result(any(group is not None for group in groups))
            except RoomStreamClosed:
                reader.finished.set_result(False)
