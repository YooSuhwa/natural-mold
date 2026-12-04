"""Coalesce committed Room trace wakes and recover missed wakes from durable chunk positions."""

import asyncio
import logging
from collections import OrderedDict
from contextvars import Context
from uuid import UUID

from sqlalchemy import JSON, String, and_, case, cast, column, func, literal, select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_physical_source import matches_room_source
from app.authz.scoping import same_private_scope
from app.conversation_gate import ROOM_OWNER_GENERATION
from app.conversation_gate.room_text import room_text_commands_available
from app.database import is_postgres, platform_session
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent, MessageEventChunk
from app.models.room_progress import RoomProgressSource
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun

logger = logging.getLogger(__name__)
type _Work = tuple[OrgContext, UUID, int]
_SCAN_LIMIT = 32
_RETRY_SECONDS = 5
_scan_after: UUID | None = None


async def _recover(actor: OrgContext, run_id: UUID, generation: int) -> None:
    from app.services.room_progress_recovery import recover_room_progress

    await recover_room_progress(actor, run_id, generation)


class RoomProgressDispatcher:
    def __init__(self, *, concurrency: int = 2, capacity: int = 64) -> None:
        self.concurrency = concurrency
        self.capacity = capacity
        self.open = True
        self.pending: OrderedDict[_Work, None] = OrderedDict()
        self.active: dict[_Work, asyncio.Task[None]] = {}
        self.dirty: set[_Work] = set()
        self.recent: OrderedDict[_Work, tuple[int, float]] = OrderedDict()

    def submit(self, work: _Work, *, horizon: int | None = None) -> None:
        if not self.open:
            return
        if horizon is not None:
            now = asyncio.get_running_loop().time()
            seen = self.recent.get(work)
            if seen is not None and seen[0] == horizon and now < seen[1]:
                return
            if work in self.active:
                return
        if work in self.active:
            # A real commit racing a scan needs one more pass after its current transaction.
            self.dirty.add(work)
            return
        if work not in self.pending and len(self.pending) >= self.capacity:
            return  # The leader will find the committed trace again.
        self.pending[work] = None
        if horizon is not None:
            self.recent[work] = (horizon, asyncio.get_running_loop().time() + _RETRY_SECONDS)
            self.recent.move_to_end(work)
            if len(self.recent) > self.capacity:
                self.recent.popitem(last=False)
        self._launch()

    def _launch(self) -> None:
        while self.open and self.pending and len(self.active) < self.concurrency:
            work, _ = self.pending.popitem(last=False)
            # No worker fence, request-scoped FGA cache, current session or API credentials
            # cross the commit. The tenant actor identifies the work for fresh runtime checks.
            self.active[work] = asyncio.create_task(self._run(work), context=Context())

    async def _run(self, work: _Work) -> None:
        try:
            await _recover(*work)
        except Exception as error:  # noqa: BLE001 - one interrupted assignment cannot stall peers
            logger.warning(
                "Room progress deferred run_id=%s error=%s", work[1], type(error).__name__
            )
        finally:
            self.active.pop(work, None)
            if work in self.dirty:
                self.dirty.discard(work)
                if self.open and len(self.pending) < self.capacity:
                    self.pending[work] = None
            self._launch()

    async def close(self) -> None:
        self.open = False
        self.pending.clear()
        self.dirty.clear()
        self.recent.clear()
        tasks = tuple(self.active.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.active.clear()


_dispatcher = RoomProgressDispatcher()


def start_room_progress() -> None:
    _dispatcher.open = True


async def stop_room_progress() -> None:
    global _scan_after  # noqa: PLW0603 - discard the process-local scan position at shutdown
    await _dispatcher.close()
    _scan_after = None


def notify_room_progress(actor: OrgContext, run_id: UUID, owner_generation: int) -> None:
    """Called only after a fenced Room native trace flush committed."""
    if room_text_commands_available() and owner_generation > 0:
        requester = OrgContext(
            tenant_id=actor.tenant_id, org_id=actor.org_id, user_id=actor.user_id
        )
        _dispatcher.submit((requester, run_id, owner_generation))


async def _candidates(
    db: AsyncSession,
    after: UUID | None,
) -> list[tuple[UUID, int, UUID, UUID, UUID, int]]:
    run, trace, chunk, marker = ConversationRun, MessageEvent, MessageEventChunk, RoomProgressSource
    physical, request, assignment = RoomAssignmentRun, RoomRequest, RoomAssignment
    run_key = cast(run.id, String)
    trace_key = trace.assistant_msg_id
    # SQLite stores native UUID columns without hyphens; PostgreSQL's indexed trace key
    # matches the canonical text of the run UUID directly.
    matching_trace = (
        (trace_key == run_key) if is_postgres(db) else (func.replace(trace_key, "-", "") == run_key)
    )
    if is_postgres(db):
        # Old traces may contain a scalar or object. Pass only arrays to the set-returning
        # function so such a trace cannot prevent discovery of other Rooms.
        payload = case(
            (func.json_typeof(cast(chunk.events, JSON)) == "array", cast(chunk.events, JSON)),
            else_=literal([], type_=JSON),
        )
        frames = func.json_array_elements(payload).table_valued(column("value", JSON))
        frame = frames.c.value
    else:
        payload = case(
            (func.json_type(chunk.events) == "array", chunk.events), else_=literal([], type_=JSON)
        )
        frames = func.json_each(payload).table_valued(column("value", JSON), column("type", String))
        frame = type_coerce(case((frames.c.type == "object", frames.c.value), else_="{}"), JSON)
    # A control frame in a mixed flush is unmarked. A takeover must only rediscover
    # chunks containing at least one privately stamped message from its own generation.
    checked = (
        select(1)
        .select_from(frames)
        .where(
            frame["method"].as_string() == "messages",
            cast(frame[ROOM_OWNER_GENERATION].as_string(), String)
            == cast(run.owner_generation, String),
        )
        .correlate(run, chunk)
        .exists()
    )
    seen = (
        select(func.max(marker.ordinal))
        .where(
            marker.trace_id == trace.id,
            marker.run_id == run.id,
            marker.owner_generation == run.owner_generation,
        )
        .correlate(trace, run)
        .scalar_subquery()
    )
    horizon = (
        select(chunk.seq_end)
        .where(
            chunk.message_event_id == trace.id,
            chunk.conversation_id == physical.conversation_id,
            chunk.assistant_msg_id == trace.assistant_msg_id,
            chunk.seq_end > func.coalesce(seen, 0),
            checked,
        )
        .order_by(chunk.seq_start.desc())
        .limit(1)
        .correlate(physical, trace, run)
        .scalar_subquery()
    )
    query = (
        select(
            physical.run_id,
            run.owner_generation,
            physical.tenant_id,
            physical.org_id,
            request.requester_user_id,
            horizon,
        )
        .select_from(run)
        .join(physical, physical.run_id == run.id)
        .join(request, and_(request.id == physical.request_id, request.room_id == physical.room_id))
        .join(
            assignment,
            and_(
                assignment.id == physical.assignment_id,
                assignment.binding_id == physical.binding_id,
            ),
        )
        .join(Conversation, Conversation.id == physical.conversation_id)
        .join(trace, and_(trace.conversation_id == physical.conversation_id, matching_trace))
        .where(
            run.status == "running",
            run.is_active,
            run.owner_generation > 0,
            run.owner_token.is_not(None),
            run.cancel_requested_at.is_(None),
            matches_room_source(),
            run.metadata_json[ADMISSION_METADATA_KEY]["surface"].as_string() == "room_text",
            run.conversation_id == physical.conversation_id,
            run.user_id == request.requester_user_id,
            run.agent_id == assignment.agent_id,
            run.tenant_id == physical.tenant_id,
            run.org_id == physical.org_id,
            same_private_scope(Conversation, run),
            Conversation.source == ROOM_SOURCE,
            assignment.is_current,
            assignment.status == "running",
            assignment.wait_reason.is_(None),
            assignment.hold_reason.is_(None),
            trace.status == "streaming",
            horizon.is_not(None),
        )
        .order_by(physical.run_id)
        .limit(_SCAN_LIMIT)
    )
    if after is not None:
        query = query.where(physical.run_id > after)
    return list((await db.execute(query)).tuples())


async def recover_room_progresses() -> None:
    """Leader fallback for a lost wake, queued-work overflow, or process replacement."""
    global _scan_after  # noqa: PLW0603 - rotate the bounded leader scan across running Rooms
    if not room_text_commands_available() or not _dispatcher.open:
        return
    async with platform_session("rooms.progress_projection") as db:
        candidates = await _candidates(db, _scan_after)
    _scan_after = candidates[-1][0] if len(candidates) == _SCAN_LIMIT else None
    for run_id, generation, tenant_id, org_id, requester_id, horizon in candidates:
        actor = OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=requester_id)
        _dispatcher.submit((actor, run_id, generation), horizon=horizon)
