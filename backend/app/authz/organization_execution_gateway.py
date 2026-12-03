"""Canonical organization execution gateway (parent Task 10, internal I9).

Every execution entry acquires, before any lower row lock:
``Tenant -> Organization -> owner TenantMember -> owner OrganizationMember ->
User KEY SHARE -> Room (room work only) -> sorted Agent lifecycle ->
sorted declared Conversation batch``
and freshly requires an active Tenant, active owner memberships and an active
user. An archived Organization is admitted only for an exact live prepared
lease. The result is a transaction-bound :class:`ExecutionTransactionProof`.

Intentional legacy-mode behaviour change: this gateway runs on every execution
entry whether or not ``settings.prepared_run_lease_enabled`` is set. Legacy
(unleased) chat/queue/API/trigger runs therefore also take the full lock prefix
and fail closed on a suspended Tenant, removed owner membership, inactive user
or archived Organization, where they previously only checked ownership.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_registry import (
    PreparedRunLeaseError,
    get_prepared_run_registry,
)
from app.agent_runtime.runtime_config import PreparedRunLease
from app.authz.execution_lock_cursor import ExecutionLockCursor, ExecutionProofError, LockClass
from app.authz.execution_transaction_tracker import (
    TransactionState,
    claimed_locks,
    current_state,
    inserted_in_transaction,
    install_execution_transaction_tracker,
)
from app.authz.org_context import OrgContext
from app.authz.organization_execution_locks import (  # noqa: E402 - re-exported
    execution_conversation_predicate,
    extend_proof_conversation,
    held_conversation,
    lock_many,
    lock_query,
    lock_row,
)
from app.authz.organization_execution_prefix import (  # noqa: E402
    lock_execution_prefix,
    unavailable,
)
from app.authz.organization_execution_proof import (
    PROOF_REQUIRED,
    ExecutionScope,
    ExecutionTransactionProof,
    execution_scope,
    live_proof,
)
from app.authz.room_execution_context import RoomExecutionContext
from app.config import settings
from app.error_codes import conversation_not_found
from app.models.conversation import Conversation
from app.models.organization import Tenant
from app.models.room import Room
from app.security import tenant_keys
from app.services import agent_lifecycle_locks

install_execution_transaction_tracker()
__all__ = [
    "acquire_execution_proof",
    "prepare_delivery_key",
    "extend_proof_conversation",
    "held_conversation",
    "lock_many",
    "lock_query",
    "lock_row",
    "lock_room_command",
    "room_command_held",
    "require_execution_prefix",
]


_TREE_ATTEMPTS = 3


async def lock_room_agent_trees(
    db: AsyncSession, actor: OrgContext, room_id: UUID, roots: Sequence[UUID]
) -> tuple[UUID, ...]:
    """Hold the selected trees together in global UUID order before any Room execution starts."""
    state = current_state(db)
    if state is None or state.room_command is None or live_proof(db) is not None:
        raise ExecutionProofError(PROOF_REQUIRED)
    captured, locked_room, cursor = state.room_command
    if locked_room != room_id or execution_scope(captured) != execution_scope(actor):
        raise ExecutionProofError("execution_scope_expansion_denied")
    for _attempt in range(_TREE_ATTEMPTS):
        before = [await agent_lifecycle_locks.read_agent_tree(db, root) for root in roots]
        ids = tuple(
            sorted(
                {value for tree in before for value in tree.agent_ids},
                key=lambda value: value.bytes,
            )
        )
        if not set(roots).issubset(ids):
            raise conversation_not_found()
        await _lock_agent_ids(db, cursor, ids)
        after = [await agent_lifecycle_locks.read_agent_tree(db, root) for root in roots]
        if before == after:
            return ids
    raise ExecutionProofError("agent_tree_changed")


async def _lock_agent_ids(
    db: AsyncSession, cursor: ExecutionLockCursor, agent_ids: Sequence[UUID]
) -> None:
    missing = [item for item in agent_ids if not cursor.holds(LockClass.AGENT_LIFECYCLE, item)]
    for agent_id in missing:
        cursor.admit(LockClass.AGENT_LIFECYCLE, agent_id)
    if missing:
        with claimed_locks(db):
            await agent_lifecycle_locks.acquire_agent_lifecycle_locks(db, missing)
        for agent_id in missing:
            cursor.record(LockClass.AGENT_LIFECYCLE, agent_id, agent_id)


async def _lock_agent_tree(
    db: AsyncSession, cursor: ExecutionLockCursor, root_agent_id: UUID
) -> tuple[UUID, ...]:
    """Lock a stable Agent tree in ascending lifecycle order, re-reading on drift.

    A concurrent link edit re-reads the tree (bounded) instead of failing; newly
    discovered members must still sort after every held lifecycle lock.
    """
    for _attempt in range(_TREE_ATTEMPTS):
        before = await agent_lifecycle_locks.read_agent_tree(db, root_agent_id)
        agent_ids = sorted(before.agent_ids or (root_agent_id,), key=lambda value: value.bytes)
        await _lock_agent_ids(db, cursor, agent_ids)
        after = await agent_lifecycle_locks.read_agent_tree(db, root_agent_id)
        if after == before:
            return tuple(agent_ids)
    raise ExecutionProofError("agent_tree_changed")


async def _extend_agent_tree(
    db: AsyncSession, proof: ExecutionTransactionProof, root_agent_id: UUID
) -> None:
    """Add an Agent tree to a live proof while the cursor is still before Conversations.

    Agents this transaction inserted join as owned state; others are locked in
    ascending lifecycle order (a lower UUID than one already held is denied).
    """
    proof.require_live(db)
    if proof.archived_bypass:
        raise ExecutionProofError("execution_scope_expansion_denied")
    snapshot = await agent_lifecycle_locks.read_agent_tree(db, root_agent_id)
    tree = sorted(snapshot.agent_ids or (root_agent_id,), key=lambda value: value.bytes)
    to_lock: list[UUID] = []
    for agent_id in tree:
        if proof.cursor.holds(LockClass.AGENT_LIFECYCLE, agent_id):
            continue
        if inserted_in_transaction(db, "agents", agent_id):
            proof.cursor.register_owned(LockClass.AGENT_LIFECYCLE, agent_id, agent_id)
            continue
        proof.cursor.admit(LockClass.AGENT_LIFECYCLE, agent_id)
        to_lock.append(agent_id)
    if to_lock:
        with claimed_locks(db):
            await agent_lifecycle_locks.acquire_agent_lifecycle_locks(db, to_lock)
        for agent_id in to_lock:
            proof.cursor.record(LockClass.AGENT_LIFECYCLE, agent_id, agent_id)
    proof.agent_ids = tuple(sorted({*proof.agent_ids, *tree}, key=lambda value: value.bytes))


async def _lock_conversations(
    db: AsyncSession,
    cursor: ExecutionLockCursor,
    context: OrgContext,
    conversation_ids: Sequence[UUID],
) -> tuple[UUID, ...]:
    ordered = tuple(sorted(set(conversation_ids), key=lambda value: value.bytes))
    locked: list[UUID] = []
    for conversation_id in ordered:
        row = await lock_row(
            db,
            cursor,
            LockClass.CONVERSATION,
            conversation_id,
            select(Conversation)
            .where(
                Conversation.id == conversation_id,
                execution_conversation_predicate(context),
            )
            .with_for_update(of=Conversation),
        )
        if row is not None:
            locked.append(conversation_id)
    return tuple(locked)


def _lease_admits_archive(
    lease: PreparedRunLease | None,
    context: OrgContext,
    root_agent_id: UUID | None,
    conversation_ids: Sequence[UUID],
) -> bool:
    """Admit an archived Organization only for the exact run of a live lease."""
    if lease is None:
        return False
    binding = lease.binding
    if (binding.tenant_id, binding.org_id, binding.user_id) != (
        context.tenant_id,
        context.org_id,
        context.user_id,
    ):
        return False
    if root_agent_id is not None and root_agent_id != binding.agent_id:
        return False
    if any(item != binding.conversation_id for item in conversation_ids):
        return False
    try:
        get_prepared_run_registry().acquire(binding, token=lease.token, digest=lease.digest)
    except PreparedRunLeaseError:
        return False
    return True


async def prepare_delivery_key(db: AsyncSession, context: OrgContext) -> None:
    """Provision a first company key before command admission acquires its shared locks.

    Creation locks the tenant FOR UPDATE. Once the execution prefix holds FOR SHARE,
    two independent first commands could deadlock on that upgrade. Established keys
    need no write lock. The key, command and run commit or roll back together.
    """
    if not settings.tenant_data_keys_enabled or live_proof(db) is not None:
        return
    state = current_state(db)
    if state is None or state.lock_count:
        raise ExecutionProofError(PROOF_REQUIRED)
    if state.room_command is not None:
        # The command provisioned its key before locking this actor and room.
        if state.room_command[0].tenant_id != context.tenant_id:
            raise ExecutionProofError("execution_scope_expansion_denied")
        return
    # The WHERE clause is rechecked after a concurrent creator commits. A warm
    # company takes no exclusive lock, even if its command runs for a long time.
    keyless = await lock_row(
        db,
        ExecutionLockCursor(),
        LockClass.TENANT,
        context.tenant_id,
        select(Tenant)
        .where(
            Tenant.id == context.tenant_id,
            Tenant.status == "active",
            Tenant.data_keys["active_key_id"].as_string().is_(None),
            Tenant.data_keys["destroyed_at"].as_string().is_(None),
        )
        .with_for_update(),
    )
    if keyless is not None:
        await tenant_keys.ensure_locked_active_key(db, keyless)


async def _lock_active_room(
    db: AsyncSession, cursor: ExecutionLockCursor, context: OrgContext, room_id: UUID
) -> Room:
    room = await lock_row(
        db,
        cursor,
        LockClass.ROOM,
        room_id,
        select(Room)
        .where(
            Room.id == room_id,
            Room.tenant_id == context.tenant_id,
            Room.org_id == context.org_id,
            Room.archived_at.is_(None),
            Room.deleted_at.is_(None),
        )
        .with_for_update(of=Room),
    )
    if room is None:
        raise conversation_not_found()
    return room


async def lock_room_command(db: AsyncSession, context: OrgContext, room_id: UUID) -> Room:
    """Serialize one room's commands before request, task, assignment and conversation locks.

    This acquires locks only. The caller checks the action's room/agent permissions.
    The same transaction may subsequently bind its new assignment to an execution proof.
    """
    if isinstance(context, RoomExecutionContext) and context.room_id != room_id:
        raise conversation_not_found()
    state = current_state(db)
    if state is None or state.lock_count:
        raise ExecutionProofError(PROOF_REQUIRED)
    proof = live_proof(db)
    if proof is not None:
        proof.require_scope(execution_scope(context))
        row = proof.cursor.held_row(LockClass.ROOM, room_id)
        if not isinstance(row, Room):
            raise ExecutionProofError("execution_scope_expansion_denied")
        return row
    if state.room_command is not None:
        captured, previous_room, cursor = state.room_command
        if (captured.tenant_id, captured.org_id, captured.user_id, previous_room) != (
            context.tenant_id,
            context.org_id,
            context.user_id,
            room_id,
        ):
            raise ExecutionProofError("execution_scope_expansion_denied")
        return await _lock_active_room(db, cursor, context, room_id)
    await prepare_delivery_key(db, context)
    cursor = ExecutionLockCursor()
    with db.no_autoflush:
        organization = await lock_execution_prefix(db, cursor, context)
        if organization.status != "active":
            raise unavailable()
        room = await _lock_active_room(db, cursor, context, room_id)
    state.room_command = (context, room_id, cursor)
    return room


def room_command_held(db: AsyncSession, room_id: UUID, *, tenant_id: UUID, org_id: UUID) -> bool:
    """Check serialization for budget/bookkeeping rows. This grants no actor rights."""
    state = current_state(db)
    if state is None:
        return False
    proof = live_proof(db)
    if proof is not None:
        row = proof.cursor.held_row(LockClass.ROOM, room_id)
    elif state.room_command is not None:
        row = state.room_command[2].held_row(LockClass.ROOM, room_id)
    else:
        return False
    return isinstance(row, Room) and (row.tenant_id, row.org_id) == (tenant_id, org_id)


async def acquire_execution_proof(
    db: AsyncSession,
    context: OrgContext,
    *,
    root_agent_id: UUID | None = None,
    conversation_ids: Sequence[UUID] = (),
    lease: PreparedRunLease | None = None,
) -> ExecutionTransactionProof:
    """Lock and revalidate the canonical prefix, or reuse this transaction's proof."""

    scope = execution_scope(context)
    if isinstance(context, RoomExecutionContext) and (
        context.access != "execute"
        or (root_agent_id is not None and root_agent_id != context.agent_id)
        or any(conversation_id != context.conversation_id for conversation_id in conversation_ids)
    ):
        raise conversation_not_found()
    existing = live_proof(db)
    if existing is not None:
        existing.require_scope(scope)
        if root_agent_id is not None and root_agent_id not in existing.agent_ids:
            with db.no_autoflush:
                await _extend_agent_tree(db, existing, root_agent_id)
        with db.no_autoflush:
            for conversation_id in sorted(conversation_ids, key=lambda value: value.bytes):
                await extend_proof_conversation(db, existing, context, conversation_id)
        return existing
    state = current_state(db)
    if state is None or state.lock_count:
        raise ExecutionProofError(PROOF_REQUIRED)
    with db.no_autoflush:
        return await _acquire(db, state, scope, context, root_agent_id, conversation_ids, lease)


async def _acquire(
    db: AsyncSession,
    state: TransactionState,
    scope: ExecutionScope,
    context: OrgContext,
    root_agent_id: UUID | None,
    conversation_ids: Sequence[UUID],
    lease: PreparedRunLease | None,
) -> ExecutionTransactionProof:
    cursor = ExecutionLockCursor()
    if state.room_command is not None:
        captured, room_id, cursor = state.room_command
        if (
            not isinstance(context, RoomExecutionContext)
            or room_id != context.room_id
            or (captured.user_id, captured.org_id, captured.tenant_id)
            != (context.user_id, context.org_id, context.tenant_id)
        ):
            raise ExecutionProofError("execution_scope_expansion_denied")
    if isinstance(context, RoomExecutionContext):
        from app.authz.room_execution_scope import (
            recheck_room_execution,
            room_execution_preflight_current,
        )

        if not room_execution_preflight_current(db, context):
            if state.room_command is not None:
                raise conversation_not_found()
            await recheck_room_execution(db, context)
    organization = await lock_execution_prefix(db, cursor, context)
    archived_bypass = False
    if organization.status != "active":
        archived_bypass = (
            not isinstance(context, RoomExecutionContext)
            and organization.status == "archived"
            and _lease_admits_archive(lease, context, root_agent_id, conversation_ids)
        )
        if not archived_bypass:
            raise unavailable()
    if isinstance(context, RoomExecutionContext):
        from app.authz.room_execution_scope import recheck_room_execution_locked

        try:
            await _lock_active_room(db, cursor, context, context.room_id)
            agent_ids = await _lock_agent_tree(db, cursor, context.agent_id)
            conversations = await _lock_conversations(
                db, cursor, context, (context.conversation_id,)
            )
            if context.conversation_id not in conversations:
                raise conversation_not_found()
            await recheck_room_execution_locked(db, context)
        except BaseException:
            # Lower locks persist until the transaction ends. A caught rejection
            # cannot restart at Tenant with a different room or actor.
            state.valid = False
            raise
    else:
        agent_ids = (
            await _lock_agent_tree(db, cursor, root_agent_id) if root_agent_id is not None else ()
        )
        conversations = await _lock_conversations(db, cursor, context, conversation_ids)
    proof = ExecutionTransactionProof(
        session=db,
        sync_session_id=id(db.sync_session),
        state=state,
        generation=state.generation,
        savepoint_generation=state.savepoint_generation,
        nonce=state.nonce,
        scope=scope,
        agent_ids=agent_ids,
        conversation_ids=conversations,
        cursor=cursor,
        archived_bypass=archived_bypass,
    )
    state.proof = proof
    return proof


async def require_execution_prefix(db: AsyncSession, context: OrgContext) -> None:
    """Parent creation gate: lock and revalidate the prefix without issuing a proof.

    Agent creation ingresses call this before inserting an Agent. The claimed
    prefix locks keep a later execution proof in the same transaction legal
    (it re-locks the same rows from the top in canonical order).
    """

    if live_proof(db) is not None:
        await acquire_execution_proof(db, context)
        return
    state = current_state(db)
    if state is None or state.lock_count:
        raise ExecutionProofError(PROOF_REQUIRED)
    cursor = ExecutionLockCursor()
    if state.room_command is not None:
        captured, room_id, cursor = state.room_command
        if (captured.tenant_id, captured.org_id, captured.user_id) != (
            context.tenant_id,
            context.org_id,
            context.user_id,
        ) or (isinstance(context, RoomExecutionContext) and context.room_id != room_id):
            raise ExecutionProofError("execution_scope_expansion_denied")
    with db.no_autoflush:
        organization = await lock_execution_prefix(db, cursor, context)
    if organization.status != "active":
        raise unavailable()
