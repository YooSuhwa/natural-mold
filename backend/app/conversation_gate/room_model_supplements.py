"""Deliver a requester's sealed Room follow-up at the next real provider send."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from langchain_core.messages import HumanMessage
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.execution_lock_cursor import LockClass
from app.authz.organization_execution_gateway import lock_row
from app.authz.organization_execution_proof import execution_scope, live_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.fence import (
    RunFence,
    RunOwnershipLost,
    current_run_fence,
    run_fence_statement,
)
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_text import read_room_text_policy, recheck_room_policy
from app.database import tenant_session
from app.feature_settings import CHAT_STEER, effective_setting
from app.models.conversation_run import ConversationRun
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomRequest, RoomTask


def supplement_reply_digest(run_id: UUID, call_id: UUID, reply_id: str) -> str:
    """Bind a checked native message identity to the exact physical dispatch."""
    return hashlib.sha256(
        b"room-supplement-response.v1\0" + run_id.bytes + call_id.bytes + reply_id.encode("utf-8")
    ).hexdigest()


async def lock_room_dispatch_owner(
    db: AsyncSession, room: RoomExecutionContext, fence: RunFence | None
) -> ConversationRun:
    proof = live_proof(db)
    if (
        proof is None
        or fence is None
        or fence.run_id != room.run_id
        or fence.conversation_id != room.conversation_id
        or (fence.tenant.tenant_id, fence.tenant.org_id, fence.tenant.user_id)
        != (room.tenant_id, room.org_id, room.user_id)
        or not proof.covers_conversation(room.conversation_id)
    ):
        raise RunOwnershipLost("Room provider dispatch has no current owner")
    proof.require_scope(execution_scope(room))
    run = await lock_row(db, proof.cursor, LockClass.RUN, fence.run_id, run_fence_statement(fence))
    if (
        run is None
        or (run.worker_instance_id, run.owner_generation, run.owner_token)
        != (fence.worker_instance_id, fence.generation, fence.owner_token)
        or run.status != "running"
        or not run.is_active
    ):
        raise RunOwnershipLost("Room provider dispatch owner changed")
    return run


@dataclass(frozen=True, slots=True)
class _Source:
    id: UUID
    receipt_id: UUID
    sequence_no: int
    digest: str
    previous_call: UUID | None

    @classmethod
    def from_row(cls, row: RoomSupplement) -> _Source:
        return cls(
            row.id, row.receipt_id, row.sequence_no, row.body_digest, row.dispatched_model_call_id
        )


@dataclass(slots=True)
class _Send:
    room: RoomExecutionContext
    policy: GatePolicy
    call_id: UUID
    sources: tuple[_Source, ...]
    reserved: bool = False


_sending: ContextVar[_Send | None] = ContextVar("room_supplement_send", default=None)


def _eligible(room: RoomExecutionContext) -> Select[tuple[RoomSupplement]]:
    row = RoomSupplement
    return select(row).where(
        row.tenant_id == room.tenant_id,
        row.org_id == room.org_id,
        row.room_id == room.room_id,
        row.request_id == room.request_id,
        row.task_id == room.task_id,
        row.assignment_id == room.assignment_id,
        row.requester_user_id == room.user_id,
        row.member_period_id == room.member_period_id,
        row.review_required_at.is_(None),
        or_(
            and_(row.placement == "running", row.source_run_id == room.run_id),
            and_(row.placement == "held", row.delivery_run_id == room.run_id),
        ),
    )


async def has_pending_supplements(room: RoomExecutionContext) -> bool:
    """A hint for after_agent. Only the following provider permit can consume a row."""
    if room.run_id is None:
        return False
    async with tenant_session(room) as db:
        stmt = _eligible(room).where(RoomSupplement.dispatched_run_id.is_(None))
        return bool(await db.scalar(select(stmt.exists())))


async def _verify_held(
    db: AsyncSession, room: RoomExecutionContext, rows: Sequence[RoomSupplement]
) -> None:
    waiting = {row.id for row in rows if row.placement == "held" and row.dispatched_run_id is None}
    if waiting:
        from app.services.room_followup_held import held_supplement_ids

        if not waiting.issubset(await held_supplement_ids(db, room)):
            raise GateRejected(GateReason.INVALID_ADMISSION)


async def told_supplements(
    room: RoomExecutionContext, *, answered: frozenset[str]
) -> list[tuple[str, HumanMessage]]:
    """What earlier requests of this Room chat added, each with the answer it was sent for.

    A later turn has a new assignment but the same chat, so its requests carry them too.
    """
    from app.conversation_gate.room_supplements import read_answered_room_supplements

    if not answered:
        return []
    async with tenant_session(room) as db:
        rows = await read_answered_room_supplements(db, room)
    return [
        (reply_id, HumanMessage(content=row.body))
        for row in rows
        if row.dispatched_run_id is not None and row.dispatched_model_call_id is not None
        for reply_id in answered
        if supplement_reply_digest(row.dispatched_run_id, row.dispatched_model_call_id, reply_id)
        == row.confirmed_reply_digest
    ]


@asynccontextmanager
async def room_supplements(
    room: RoomExecutionContext,
    policy: GatePolicy,
    *,
    answered: frozenset[str],
    call_id: UUID,
) -> AsyncIterator[tuple[HumanMessage, ...]]:
    """Build a finite, ordered batch. A prior ambiguous send must never run again.

    A caller that received an answer it cannot use passes the same ``call_id`` again: those rows,
    and any that arrived since, then belong to the answer of the repeated request.
    """
    if room.run_id is None or room.access != "execute" or policy.surface != "room_text":
        raise GateRejected(GateReason.INVALID_ADMISSION)
    documents: list[HumanMessage] = []
    sources: tuple[_Source, ...] = ()
    async with tenant_session(room) as db:
        rows = (
            await db.scalars(
                _eligible(room)
                .options(
                    load_only(
                        RoomSupplement.id,
                        RoomSupplement.placement,
                        RoomSupplement.dispatched_run_id,
                        RoomSupplement.dispatched_model_call_id,
                        RoomSupplement.confirmed_reply_digest,
                    )
                )
                .order_by(RoomSupplement.sequence_no)
            )
        ).all()
        pending = [
            row
            for row in rows
            if row.dispatched_run_id is None
            or (
                row.dispatched_run_id == room.run_id
                and row.dispatched_model_call_id == call_id
                and row.confirmed_reply_digest is None
            )
        ]
        for row in rows:
            if row not in pending and (
                row.dispatched_run_id != room.run_id
                or row.dispatched_model_call_id is None
                or row.confirmed_reply_digest is None
                or not any(
                    supplement_reply_digest(room.run_id, row.dispatched_model_call_id, ident)
                    == row.confirmed_reply_digest
                    for ident in answered
                )
            ):
                raise GateRejected(GateReason.INVALID_ADMISSION)
        if pending:
            from app.authz.room_execution_scope import recheck_room_execution
            from app.conversation_gate.room_supplements import read_room_supplement

            await recheck_room_execution(db, room)
            if (await effective_setting(db, CHAT_STEER, room)).value is not True:
                raise GateRejected(GateReason.INVALID_ADMISSION)
            current = await read_room_text_policy(db, room.tenant_id)
            if current.version != policy.version:
                raise GateRejected(GateReason.STALE_POLICY)
            policy = current
            request = await db.get(RoomRequest, room.request_id)
            task = await db.get(RoomTask, room.task_id)
            if request is None or task is None:
                raise GateRejected(GateReason.INVALID_ADMISSION)
            await _verify_held(db, room, pending)
            for row in pending:
                checked = await read_room_supplement(
                    db, request=request, task=task, supplement_id=row.id, policy=policy
                )
                documents.append(HumanMessage(content=checked.body))
            sources = tuple(map(_Source.from_row, pending))
    token = _sending.set(_Send(room, policy, call_id, sources))
    try:
        yield tuple(documents)
    finally:
        _sending.reset(token)


async def reserve_locked_supplements(db: AsyncSession, room: RoomExecutionContext) -> bool:
    """Fence the body-free dispatch receipt. Caller commits immediately before external I/O."""
    send = _sending.get()
    if send is None or not send.sources:
        return False
    if send.room != room or room.run_id is None or send.reserved:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    run = await lock_room_dispatch_owner(db, room, current_run_fence())
    if (
        run.captured_feature(CHAT_STEER) is not True
        or (await effective_setting(db, CHAT_STEER, room)).value is not True
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await recheck_room_policy(db, room.tenant_id, send.policy)
    rows = (
        await db.scalars(
            _eligible(room)
            .where(RoomSupplement.id.in_(source.id for source in send.sources))
            .order_by(RoomSupplement.sequence_no)
            .execution_options(populate_existing=True)
        )
    ).all()
    if tuple(map(_Source.from_row, rows)) != send.sources:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await _verify_held(db, room, rows)
    now = datetime.now(UTC)
    for row in rows:
        if row.dispatched_run_id is None:
            row.dispatched_run_id = room.run_id
            row.dispatched_model_call_id = send.call_id
            row.dispatched_at = now
    await db.flush()
    send.reserved = True
    return True


def current_supplement_send() -> _Send | None:
    return _sending.get()


async def confirm_supplement_reply(
    room: RoomExecutionContext, *, call_id: UUID, reply_id: str | None, send: _Send | None = None
) -> None:
    """Record the native checked reply before the graph may persist or publish its result.

    ``send`` is an earlier send whose blank answer turned out to be the run's last one.
    """
    from app.authz.organization_execution_gateway import acquire_execution_proof
    from app.authz.room_execution_scope import recheck_room_execution

    send = send or _sending.get()
    if (
        send is None
        or send.room != room
        or send.call_id != call_id
        or not send.sources
        or room.run_id is None
        or not isinstance(reply_id, str)
        or not 0 < len(reply_id) <= 200
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    async with tenant_session(room) as db:
        await recheck_room_execution(db, room)
        await acquire_execution_proof(db, room)
        await lock_room_dispatch_owner(db, room, current_run_fence())
        await recheck_room_policy(db, room.tenant_id, send.policy)
        rows = (
            await db.scalars(
                _eligible(room)
                .where(
                    RoomSupplement.dispatched_run_id == room.run_id,
                    RoomSupplement.dispatched_model_call_id == call_id,
                )
                .order_by(RoomSupplement.sequence_no)
            )
        ).all()
        if [row.id for row in rows] != [source.id for source in send.sources] or any(
            row.confirmed_reply_digest is not None for row in rows
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        digest = supplement_reply_digest(room.run_id, call_id, reply_id)
        for row in rows:
            row.confirmed_reply_digest = digest
        await db.commit()
