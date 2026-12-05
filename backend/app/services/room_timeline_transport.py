"""Observe an authorized Room. PostgreSQL sessions end before an ASGI body is sent."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from typing import Literal
from uuid import UUID, uuid4

import anyio
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.office_access import office_writable
from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.database import tenant_session
from app.exceptions import AppError
from app.models.room_journal import RoomEvent
from app.schemas.office_work_record import OfficeWorkRecord
from app.schemas.room_timeline import RoomHistoryPage
from app.schemas.room_work_items import (
    OfficeCollaborationAssignments,
    RoomActiveAssignments,
    RoomAgentWorkPage,
    RoomWorkItemPage,
    WorkGroup,
)
from app.security.room_timeline_cursor import open_position, snapshot_required
from app.services.room_journal import journal_watermark, snapshot_journal
from app.services.room_read_positions import first_unread_message, issue_read_window
from app.services.room_timeline_audience import (
    DENIED,
    RESET,
    UNAVAILABLE,
    RoomTimelineAudience,
    TimelineViewer,
)
from app.services.room_timeline_detail_guard import room_detail_hints
from app.services.room_timeline_fanout import RoomPublicPostFanout
from app.services.room_timeline_observation import (
    ObservationResponse,
    OutgoingGroup,
    encode_frame,
    encode_group,
    terminal,
)
from app.services.room_timeline_projection import TimelineScope, project_room_event, timeline_scope
from app.services.room_timeline_roster_guard import room_roster_hint, roster_guard_snapshot
from app.services.room_timeline_snapshot import snapshot_page, snapshot_response
from app.services.room_timeline_stream import (
    RoomEventRef,
    RoomStreamKey,
    RoomTimelineHub,
    RoomTimelineSubscription,
)
from app.services.room_timeline_stream_queue import RoomStreamClosed

_log = logging.getLogger(__name__)


def _live_session(expires_at: int) -> None:
    if expires_at <= time.time():
        raise AppError("AG_UI_READ_DENIED", "다시 로그인해 주세요.", status=401)


def _check_scope(expected: TimelineScope, actual: TimelineScope) -> None:
    if actual.visibility_digest != expected.visibility_digest:
        raise snapshot_required()


def _close_code(exc: AppError) -> str:
    if exc.status in (401, 403, 404):
        return DENIED
    if exc.status == 409:
        return RESET
    return UNAVAILABLE


def _candidates(scope: TimelineScope, ids: Sequence[UUID]) -> Select[tuple[RoomEvent]]:
    e = RoomEvent
    return (
        select(e)
        .where(
            e.tenant_id == scope.tenant_id,
            e.org_id == scope.org_id,
            e.room_id == scope.room_id,
            e.id.in_(ids),
            or_(
                and_(e.audience == "room", e.recipient_user_id.is_(None)),
                and_(e.audience == "requester", e.recipient_user_id == scope.user_id),
            ),
        )
        .order_by(e.seq)
    )


class RoomTimelineTransport:
    def __init__(self, hub: RoomTimelineHub[OutgoingGroup], audience: RoomTimelineAudience) -> None:
        self.hub, self.audience = hub, audience
        self.public_posts = RoomPublicPostFanout(hub.capacity, audience)

    @asynccontextmanager
    async def _section(self, actor: OrgContext) -> AsyncIterator[AsyncSession]:
        async with self.hub.capacity.database(), tenant_session(actor) as db:
            yield db

    @asynccontextmanager
    async def _work_reader(
        self, actor: OrgContext, expires: int, room_id: UUID
    ) -> AsyncIterator[tuple[AsyncSession, TimelineScope]]:
        _live_session(expires)
        async with self._section(actor) as db:
            await roster_guard_snapshot(db)
            scope = await timeline_scope(db, actor, room_id=room_id)
        async with self._section(actor) as db:
            await roster_guard_snapshot(db)
            fresh = await timeline_scope(db, actor, room_id=room_id)
            _check_scope(scope, fresh)
            yield db, fresh
        _live_session(expires)

    async def work_items(
        self,
        actor: OrgContext,
        expires: int,
        room_id: UUID,
        group: WorkGroup,
        offset: int,
        limit: int,
        proposal_id: UUID | None = None,
        *,
        kind: Literal["approval"] | None = None,
    ) -> RoomWorkItemPage:
        from app.services.room_work_items import work_items

        async with self._work_reader(actor, expires, room_id) as (db, scope):
            return await work_items(db, actor, scope, group, offset, limit, proposal_id, kind=kind)

    async def active_assignments(
        self,
        actor: OrgContext,
        expires: int,
        room_id: UUID,
        *,
        include_decisions: bool = False,
        include_collaboration: bool = False,
    ) -> RoomActiveAssignments:
        from app.services.room_active_assignments import active_assignments

        async with self._work_reader(actor, expires, room_id) as (db, scope):
            return await active_assignments(
                db,
                actor,
                scope,
                include_decisions=include_decisions,
                include_collaboration=include_collaboration,
            )

    async def office_collaboration(
        self, actor: OrgContext, expires: int, room_id: UUID, assignment_ids: tuple[UUID, ...]
    ) -> OfficeCollaborationAssignments:
        from app.services.room_active_assignments import read_office_collaboration

        async with self._work_reader(actor, expires, room_id) as (db, scope):
            await office_writable(db, actor)
            projection = await read_office_collaboration(db, actor, scope, assignment_ids)
        # An office or membership change during a repeatable-read projection
        # becomes visible only after leaving that transaction.
        async with self._section(actor) as db:
            await office_writable(db, actor)
            await authorize_room(db, actor, room_id, authz=scope.authz)
        _live_session(expires)
        return projection

    async def office_record(
        self, actor: OrgContext, expires: int, room_id: UUID, assignment_id: UUID, attempt_no: int
    ) -> OfficeWorkRecord:
        from app.services.office_work_record import (
            read_office_work_record,
            verify_office_record_audience,
        )

        async with self._work_reader(actor, expires, room_id) as (db, scope):
            await office_writable(db, actor)
            record = await read_office_work_record(db, actor, scope, assignment_id, attempt_no)
        async with self._section(actor) as db:
            await office_writable(db, actor)
            await verify_office_record_audience(db, actor, scope, record)
        _live_session(expires)
        return record

    async def agent_history(
        self,
        actor: OrgContext,
        expires: int,
        room_id: UUID,
        agent_id: UUID,
        current: bool,
        offset: int,
        limit: int,
    ) -> RoomAgentWorkPage:
        from app.services.room_agent_history import agent_history

        async with self._work_reader(actor, expires, room_id) as (db, scope):
            return await agent_history(db, actor, scope, agent_id, current, offset, limit)

    async def snapshot(
        self,
        actor: OrgContext,
        expires: int,
        room_id: UUID,
        assignment_id: UUID | None,
        *,
        limit: int,
        before: str | None = None,
        thread_id: UUID | None = None,
        bidirectional: bool = False,
        read_evidence: bool = False,
        first_unread: bool = False,
        viewer_cursor: str | None = None,
        around: UUID | None = None,
        after: str | None = None,
    ) -> RoomHistoryPage:
        _live_session(expires)
        async with (
            self._section(actor) as db,
            snapshot_journal(db, actor, room_id=room_id) as horizon,
        ):
            scope = await timeline_scope(
                db, actor, room_id=room_id, assignment_id=assignment_id, thread_id=thread_id
            )
            if viewer_cursor is not None:
                viewer = open_position(
                    viewer_cursor, actor, room_id, assignment_id, scope.visibility_digest, "stream"
                )
                if viewer.through > horizon:
                    raise snapshot_required()
            through, page = horizon, None
            if not first_unread:
                page, through = await snapshot_page(
                    db,
                    actor,
                    scope,
                    horizon,
                    limit=limit,
                    before=before,
                    around=around,
                    after=after,
                )
        # Resolve the recipient again at the serving boundary. Private items/grants can
        # disappear without any room-visible epoch changing.
        async with self._section(actor) as db:
            await roster_guard_snapshot(db)
            fresh = await timeline_scope(
                db, actor, room_id=room_id, assignment_id=assignment_id, thread_id=thread_id
            )
            _check_scope(scope, fresh)
            unread = await first_unread_message(db, actor, fresh, through) if first_unread else None
            if (
                page is None
                or read_evidence
                or assignment_id
                or thread_id
                or page.items
                or page.assignments
                or page.progress
                or any(m.reply_to_id for m in page.messages)
            ):
                page, through = await snapshot_page(
                    db,
                    actor,
                    fresh,
                    through,
                    limit=limit,
                    before=before,
                    around=unread or around,
                    after=after,
                )
            window = (
                await issue_read_window(db, actor, fresh, page, through) if read_evidence else None
            )
            _live_session(expires)
        # Pre-3-4 clients accept only nextCursor in their history schema.
        if not bidirectional:
            page.next_after = None
        response = snapshot_response(actor, fresh, page, through)
        response.first_unread_id = unread
        response.read_window = window
        return response

    async def observe(
        self,
        actor: OrgContext,
        expires: int,
        room_id: UUID,
        assignment_id: UUID | None,
        *,
        after: str | None,
        live_provenance: bool = False,
    ) -> StreamingResponse:
        _live_session(expires)
        key = RoomStreamKey(actor.tenant_id, actor.org_id, room_id)
        async with self._section(actor) as db:
            await roster_guard_snapshot(db)
            service = current_authz()
            roster_hint = await room_roster_hint(db, key, multiplayer=rooms_multiplayer(service))
            detail_hint = (
                (await room_detail_hints(db, key, (assignment_id,))).get(assignment_id)
                if assignment_id is not None
                else None
            )
            scope = await timeline_scope(
                db, actor, room_id=room_id, assignment_id=assignment_id, authz=service
            )
        owned = AsyncExitStack()
        try:
            sub = await owned.enter_async_context(
                self.hub.subscribe(key, user_id=actor.user_id, assignment_id=assignment_id)
            )
            # The listener is installed before reading the watermark. The durable keyset
            # still catches commits missed while PostgreSQL's notification channel is down.
            if after is None:
                raise snapshot_required()
            start = open_position(
                after, actor, room_id, assignment_id, scope.visibility_digest, "stream"
            )
            async with self._section(actor) as db:
                opened_through = await journal_watermark(db, actor, room_id=room_id)
                if start.through > opened_through:
                    raise snapshot_required()
            owned.enter_context(
                self.audience.register(
                    sub.member, TimelineViewer(actor, scope, expires, roster_hint, detail_hint)
                )
            )
            sub.start_after(start.position)
            body = self._stream(
                key,
                scope,
                actor,
                sub,
                expires,
                opened_through=opened_through,
                live_provenance=live_provenance and assignment_id is None,
            )
            owned.push_async_callback(body.aclose)
            return ObservationResponse(
                body, owned, on_stall=lambda: sub.close("ROOM_STREAM_OVERFLOW")
            )
        except BaseException:
            with anyio.CancelScope(shield=True):
                await owned.aclose()
            raise

    async def _produce(
        self,
        sub: RoomTimelineSubscription[OutgoingGroup],
        actor: OrgContext,
        scope: TimelineScope,
        opened_through: int,
        replay_sent: asyncio.Event,
    ) -> None:
        try:
            while True:
                refs = await sub.next_candidates()
                # The journal retains historical rows. Materialize the next replay group only
                # after sending the preceding group, keeping live queue limits for new commits.
                first_live = 0
                for ref in refs:
                    if ref.seq > opened_through:
                        break
                    await self._project_batch(sub, (ref,), actor, scope, replay_sent=replay_sent)
                    first_live += 1
                if first_live < len(refs):
                    await self._project_batch(sub, refs[first_live:], actor, scope)
        except RoomStreamClosed:
            pass
        except AppError as exc:
            sub.close(_close_code(exc))
        except Exception:  # noqa: BLE001 -- a failed projection can never fall back to raw rows
            _log.warning("Room observation projection unavailable", exc_info=False)
            sub.close(UNAVAILABLE)

    async def _project_batch(
        self,
        sub: RoomTimelineSubscription[OutgoingGroup],
        refs: Sequence[RoomEventRef],
        actor: OrgContext,
        scope: TimelineScope,
        *,
        replay_sent: asyncio.Event | None = None,
    ) -> None:
        key = RoomStreamKey(actor.tenant_id, actor.org_id, scope.room_id)
        if replay_sent is not None:
            replay_sent.clear()
        handled = await self.public_posts.try_project(key, refs, sub, actor, scope)
        if handled is not None:
            if handled and replay_sent is not None:
                await replay_sent.wait()
            return
        if denial := await self.audience.for_frame(key, sub.member):
            sub.close(denial)
            return
        # A fresh recipient check covers the roster, permissions, period and policy.
        # Event-specific readers still validate the signed source and requester rights.
        queued = False
        async with self._section(actor) as db:
            events = (await db.scalars(_candidates(scope, [ref.event_id for ref in refs]))).all()
            for event in events:
                if event.kind in {
                    "room.metadata",
                    "room.instructions",
                    "room.updated",
                    "instruction.updated",
                }:
                    if not scope.assignment_id and event.audience == "room":
                        raise snapshot_required()
                    continue
                projected = await project_room_event(db, actor, scope, event)
                group = encode_group(actor, scope, event, projected)
                if group:
                    queued = True
                    sub.outbound.put(
                        group, size=group.size, intermediate_assignment=group.intermediate
                    )

        if queued and replay_sent is not None:
            # The consumer acknowledges the group after its final frame. No DB slot is held.
            await replay_sent.wait()

    async def _guard_private(
        self, actor: OrgContext, scope: TimelineScope, group: OutgoingGroup
    ) -> None:
        async with self._section(actor) as db:
            # Verify the recipient and every source reference against one committed view.
            await roster_guard_snapshot(db)
            fresh = await timeline_scope(
                db, actor, room_id=scope.room_id, assignment_id=scope.assignment_id
            )
            _check_scope(scope, fresh)
            event = await db.scalar(_candidates(fresh, [group.event_id]))
            if event is None:
                raise room_not_found()
            frames = await project_room_event(db, actor, fresh, event)
            if tuple(map(encode_frame, frames)) != group.frames[:-1]:
                raise snapshot_required()

    async def _stream(
        self,
        key: RoomStreamKey,
        scope: TimelineScope,
        actor: OrgContext,
        sub: RoomTimelineSubscription[OutgoingGroup],
        expires: int,
        *,
        opened_through: int,
        live_provenance: bool,
    ) -> AsyncGenerator[bytes, None]:
        identity = {"runId": f"mroom1:subscribe:{uuid4()}", "threadId": str(scope.room_id)}
        replay_sent = asyncio.Event()
        replay_sent.set()
        producer = asyncio.create_task(
            self._produce(sub, actor, scope, opened_through, replay_sent)
        )
        try:
            yield encode_frame({"type": "RUN_STARTED", "protocolVersion": "1.0", **identity})
            while True:
                try:
                    async with asyncio.timeout(15):
                        group = await sub.outbound.get()
                except TimeoutError:
                    sub.ensure_open()
                    yield b": keep-alive\n\n"
                    continue
                for frame in group.frames:
                    sub.ensure_open()
                    if group.private:
                        await self._guard_private(actor, scope, group)
                    if denial := await self.audience.for_frame(key, sub.member):
                        raise RoomStreamClosed(denial)
                    _live_session(expires)
                    sub.ensure_open()
                    if live_provenance and group.seq > opened_through:
                        # Deliver both SSE events in the same authorized ASGI write. A hidden
                        # event or a replayed group must not announce the live boundary.
                        frame = (
                            encode_frame(
                                {
                                    "type": "CUSTOM",
                                    "name": "moldy.room.live",
                                    "value": {
                                        "version": 1,
                                        "roomId": str(scope.room_id),
                                        "assignmentId": None,
                                    },
                                }
                            )
                            + frame
                        )
                        live_provenance = False
                    yield frame
                replay_sent.set()
        except RoomStreamClosed as exc:
            if exc.code == "ROOM_STREAM_CLOSED":
                yield encode_frame({"type": "RUN_FINISHED", **identity})
            else:
                yield terminal(exc.code)
        except AppError as exc:
            yield terminal(_close_code(exc))
        except Exception:  # noqa: BLE001 -- all observation faults terminate without content
            _log.warning("Room observation delivery unavailable", exc_info=False)
            yield terminal(UNAVAILABLE)
        finally:
            producer.cancel()
            with anyio.CancelScope(shield=True), suppress(asyncio.CancelledError):
                await producer


def install_room_timeline(app: FastAPI) -> None:
    from app.services.room_timeline_stream_capacity import RoomStreamCapacity
    from app.services.room_timeline_stream_db import create_room_timeline_hub

    capacity = RoomStreamCapacity()
    audience = RoomTimelineAudience(capacity)
    hub: RoomTimelineHub[OutgoingGroup] = create_room_timeline_hub(
        audience.batch, capacity=capacity
    )
    app.state.room_timeline = RoomTimelineTransport(hub, audience)
    app.state.room_timeline_audience = audience
    app.state.room_timeline_hub = hub
