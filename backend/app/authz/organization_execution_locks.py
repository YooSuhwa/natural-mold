"""Claimed, cursor-ordered lock statements for execution proofs (internal I9).

Every canonical execution lock taken after the gateway prefix goes through
these helpers so the tracker sees a one-use claim and the proof's cursor
enforces class order (held rows are reused without SQL).
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, false, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped

from app.authz.execution_lock_cursor import ExecutionLockCursor, ExecutionProofError, LockClass
from app.authz.execution_transaction_tracker import inserted_in_transaction, issue_claim
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import (
    ExecutionTransactionProof,
    execution_scope,
    live_proof,
)
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate
from app.models.conversation import ROOM_SOURCE, Conversation


def execution_conversation_predicate(context: OrgContext) -> ColumnElement[bool]:
    """A room assignment can open only its hidden thread; a private actor cannot open one."""
    scope = private_scope_predicate(Conversation, context)
    if isinstance(context, RoomExecutionContext):
        if context.access != "execute":
            return false()
        return and_(
            scope,
            Conversation.id == context.conversation_id,
            Conversation.agent_id == context.agent_id,
            Conversation.source == ROOM_SOURCE,
        )
    return and_(scope, Conversation.source != ROOM_SOURCE)


def matches_execution_conversation(row: Conversation, context: OrgContext) -> bool:
    """The same boundary on already-held or newly inserted (unflushed) ORM state."""
    if (row.tenant_id, row.org_id, row.user_id) != (
        context.tenant_id,
        context.org_id,
        context.user_id,
    ):
        return False
    if isinstance(context, RoomExecutionContext):
        return (
            context.access == "execute"
            and row.id == context.conversation_id
            and row.agent_id == context.agent_id
            and row.source == ROOM_SOURCE
        )
    return row.source != ROOM_SOURCE


class IdentifiedRow(Protocol):
    """A locked ORM row; its ``id`` is the cursor resource key."""

    id: Mapped[UUID]


async def lock_row[T](
    db: AsyncSession,
    cursor: ExecutionLockCursor,
    lock_class: LockClass,
    resource_id: UUID,
    statement: Select[tuple[T]],
) -> T | None:
    """Run one claimed locking statement in cursor order; held rows skip SQL."""

    if not cursor.admit(lock_class, resource_id):
        return cursor.held_row(lock_class, resource_id)
    row = await db.scalar(
        statement.execution_options(populate_existing=True, autoflush=False, **issue_claim(db))
    )
    if row is not None:
        cursor.record(lock_class, resource_id, row)
    return row


async def lock_query[T: IdentifiedRow](
    db: AsyncSession,
    lock_class: LockClass,
    statement: Select[tuple[T]],
) -> T | None:
    """Run one locking query whose row id is unknown in advance (e.g. SKIP LOCKED).

    Inside a live proof the statement carries a claim and its row is recorded
    in cursor order; without a proof it runs unchanged (nothing to police).
    """

    rows = await lock_many(db, lock_class, statement)
    return rows[0] if rows else None


async def lock_many[T: IdentifiedRow](
    db: AsyncSession,
    lock_class: LockClass,
    statement: Select[tuple[T]],
) -> list[T]:
    proof = live_proof(db)
    if proof is None:
        return list((await db.scalars(statement)).all())
    position = proof.cursor.position
    if position is not None and lock_class < position and lock_class < LockClass.RUN:
        raise ExecutionProofError("execution_scope_expansion_denied")
    rows = list((await db.scalars(statement.execution_options(**issue_claim(db)))).all())
    for row in rows:
        resource_id = row.id
        if proof.cursor.admit(lock_class, resource_id):
            proof.cursor.record(lock_class, resource_id, row)
    return rows


async def _run_capacity_mutex(db: AsyncSession, tenant_id: UUID) -> None:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))").execution_options(
            **issue_claim(db)
        ),
        {"key": f"moldy:run-capacity:{tenant_id}"},
    )


async def lock_run_capacity(db: AsyncSession, tenant_id: UUID) -> None:
    """Serialize capped admissions after the caller has locked the execution targets.

    PostgreSQL releases the mutex on commit or rollback. Checking the count in
    the next statement gives a fresh snapshot even if this one had to wait.
    """
    proof = live_proof(db)
    if proof is not None and not proof.cursor.admit(LockClass.RUN_CAPACITY, tenant_id):
        return
    await _run_capacity_mutex(db, tenant_id)
    if proof is not None:
        proof.cursor.record(LockClass.RUN_CAPACITY, tenant_id)


async def lock_run_capacity_last(db: AsyncSession, tenant_id: UUID) -> None:
    """The same mutex as the last lock of a transaction, without consulting its proof.

    Issuing a job opens a savepoint, after which the transaction's proof can no longer be
    read. Whoever counts capacity after that step takes the mutex here: it is reentrant
    for a transaction that already holds it, and nothing may be locked after it.
    """
    await _run_capacity_mutex(db, tenant_id)


async def extend_proof_conversation(
    db: AsyncSession, proof: ExecutionTransactionProof, context: OrgContext, conversation_id: UUID
) -> Conversation | None:
    """Add one Conversation to the proof's batch in cursor order (later classes deny)."""

    proof.require_live(db)
    proof.require_scope(execution_scope(context))
    if proof.covers_conversation(conversation_id):
        return held_conversation(db, conversation_id, context=context)
    if proof.archived_bypass:
        # An archived-org proof is bound to its lease's exact Conversation.
        raise ExecutionProofError("execution_scope_expansion_denied")
    if inserted_in_transaction(db, Conversation.__tablename__, conversation_id):
        # Created by this transaction: no other transaction can hold it, so it
        # joins as exact owned state without a lock or cursor movement.
        owned = await db.get(Conversation, conversation_id)
        if owned is None or not matches_execution_conversation(owned, context):
            return None
        proof.cursor.register_owned(LockClass.CONVERSATION, conversation_id, owned)
        proof.conversation_ids = (*proof.conversation_ids, conversation_id)
        return owned
    row = await lock_row(
        db,
        proof.cursor,
        LockClass.CONVERSATION,
        conversation_id,
        select(Conversation)
        .where(Conversation.id == conversation_id, execution_conversation_predicate(context))
        .with_for_update(of=Conversation),
    )
    if row is not None:
        proof.conversation_ids = tuple(
            sorted((*proof.conversation_ids, conversation_id), key=lambda value: value.bytes)
        )
    return row


def held_conversation(
    db: AsyncSession, conversation_id: UUID, *, context: OrgContext | None = None
) -> Conversation | None:
    """Return the live proof's locked Conversation row (no SQL), if it holds one."""

    proof = live_proof(db)
    if proof is None:
        return None
    row = proof.cursor.held_row(LockClass.CONVERSATION, conversation_id)
    if not isinstance(row, Conversation):
        return None
    if context is None:
        return row if proof.scope.room_execution is None and row.source != ROOM_SOURCE else None
    if proof.scope != execution_scope(context) or not matches_execution_conversation(row, context):
        return None
    return row
