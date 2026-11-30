"""Transaction-scoped serialization for Agent lifecycle writers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from hashlib import blake2b
from typing import Final
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink

_ADVISORY_NAMESPACE: Final = b"moldy-agent-v1"
_GRAPH_RETRY_LIMIT: Final = 3


@dataclass(frozen=True, slots=True)
class AgentLifecycleLockKey:
    agent_id: UUID
    key1: int
    key2: int


@dataclass(frozen=True, slots=True)
class AgentTreeMember:
    agent_id: UUID
    user_id: UUID
    org_id: UUID
    tenant_id: UUID
    archived: bool


@dataclass(frozen=True, slots=True)
class AgentTreeEdge:
    parent_agent_id: UUID
    child_agent_id: UUID


@dataclass(frozen=True, slots=True)
class AgentTreeSnapshot:
    root_agent_id: UUID
    members: tuple[AgentTreeMember, ...]
    edges: tuple[AgentTreeEdge, ...]

    @property
    def agent_ids(self) -> tuple[UUID, ...]:
        return tuple(member.agent_id for member in self.members)


class AgentLifecycleTransactionDirtyError(RuntimeError):
    __slots__ = ("root_agent_id",)

    def __init__(self, root_agent_id: UUID) -> None:
        self.root_agent_id = root_agent_id
        super().__init__(root_agent_id)

    def __str__(self) -> str:
        return f"Agent lifecycle locking requires a clean session: {self.root_agent_id}"


class AgentTreeChangedError(RuntimeError):
    __slots__ = ("root_agent_id", "attempts")

    def __init__(self, root_agent_id: UUID, attempts: int) -> None:
        self.root_agent_id = root_agent_id
        self.attempts = attempts
        super().__init__(root_agent_id, attempts)

    def __str__(self) -> str:
        return (
            f"Agent tree changed during {self.attempts} lifecycle lock attempts: "
            f"{self.root_agent_id}"
        )


def lifecycle_advisory_key(agent_id: UUID) -> AgentLifecycleLockKey:
    """Map an Agent UUID to PostgreSQL's stable signed two-int32 lock form."""
    digest = blake2b(agent_id.bytes, digest_size=8, person=_ADVISORY_NAMESPACE).digest()
    return AgentLifecycleLockKey(
        agent_id=agent_id,
        key1=int.from_bytes(digest[:4], byteorder="big", signed=True),
        key2=int.from_bytes(digest[4:], byteorder="big", signed=True),
    )


def ordered_lifecycle_lock_keys(agent_ids: Iterable[UUID]) -> tuple[AgentLifecycleLockKey, ...]:
    """Deduplicate and order lifecycle locks by UUID bytes before acquisition."""
    return tuple(
        lifecycle_advisory_key(agent_id)
        for agent_id in sorted(set(agent_ids), key=lambda item: item.bytes)
    )


async def read_agent_tree(db: AsyncSession, root_agent_id: UUID) -> AgentTreeSnapshot:
    """Read only identity/scope/archive metadata for one executable tree."""
    tree = select(Agent.id.label("agent_id")).where(Agent.id == root_agent_id).cte(recursive=True)
    tree = tree.union(
        select(AgentSubAgentLink.sub_agent_id).join(
            tree, AgentSubAgentLink.parent_agent_id == tree.c.agent_id
        )
    )
    # Read vertices and outgoing edges from a single database snapshot. The recursive
    # UNION (not UNION ALL) visits even a cyclic or multiply linked agent only once.
    rows = await db.execute(
        select(
            tree.c.agent_id,
            Agent.id,
            Agent.user_id,
            Agent.org_id,
            Agent.tenant_id,
            Agent.archived_at,
            AgentSubAgentLink.sub_agent_id,
        )
        .select_from(tree)
        .outerjoin(Agent, Agent.id == tree.c.agent_id)
        .outerjoin(AgentSubAgentLink, AgentSubAgentLink.parent_agent_id == tree.c.agent_id)
        .order_by(tree.c.agent_id, AgentSubAgentLink.sub_agent_id)
        .execution_options(autoflush=False)
    )
    members: dict[UUID, AgentTreeMember] = {}
    edges: list[AgentTreeEdge] = []
    for parent_id, agent_id, user_id, org_id, tenant_id, archived_at, child_id in rows:
        if agent_id is not None and agent_id not in members:
            members[agent_id] = AgentTreeMember(
                agent_id, user_id, org_id, tenant_id, archived_at is not None
            )
        if child_id is not None:
            edges.append(AgentTreeEdge(parent_id, child_id))
    return AgentTreeSnapshot(root_agent_id, tuple(members.values()), tuple(edges))


async def acquire_agent_lifecycle_locks(db: AsyncSession, agent_ids: Iterable[UUID]) -> None:
    """Acquire transaction locks before any Conversation/Run/Input row lock."""
    for lock in ordered_lifecycle_lock_keys(agent_ids):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:key1, :key2)"),
            {"key1": lock.key1, "key2": lock.key2},
        )


async def lock_agent_tree(
    db: AsyncSession,
    root_agent_id: UUID,
    *,
    parent_lock: Callable[[], Awaitable[None]] | None = None,
) -> AgentTreeSnapshot:
    """Lock a stable tree at a clean, metadata-only transaction boundary.

    A graph drift rolls back the whole metadata transaction so transaction-level
    locks release before the retry. Callers must invoke this before staging any
    writes; pending ORM state is rejected rather than silently discarded.
    ``parent_lock`` takes a row that precedes the lifecycle locks in the canonical
    order; it runs on every attempt because the drift rollback releases it too.
    """
    if db.new or db.dirty or db.deleted:
        raise AgentLifecycleTransactionDirtyError(root_agent_id)
    for _attempt in range(_GRAPH_RETRY_LIMIT):
        if parent_lock is not None:
            await parent_lock()
        before = await read_agent_tree(db, root_agent_id)
        await acquire_agent_lifecycle_locks(db, before.agent_ids or (root_agent_id,))
        after = await read_agent_tree(db, root_agent_id)
        if after == before:
            return after
        await db.rollback()
    raise AgentTreeChangedError(root_agent_id=root_agent_id, attempts=_GRAPH_RETRY_LIMIT)


def _pending_tree_state_intersects(db: AsyncSession, snapshot: AgentTreeSnapshot) -> bool:
    """Detect staged ORM state that could change or be clobbered by this tree load."""
    agent_ids = set(snapshot.agent_ids)
    agent_ids.add(snapshot.root_agent_id)
    for entity in (*db.new, *db.dirty, *db.deleted):
        entity_type = type(entity)
        if entity_type is Agent and entity.id in agent_ids:
            return True
        if entity_type is AgentSubAgentLink:
            parent_id = entity.parent_agent_id
            if parent_id is None or parent_id in agent_ids:
                return True
    return False


async def lock_agent_tree_preserving_unrelated_writes(
    db: AsyncSession, root_agent_id: UUID
) -> AgentTreeSnapshot:
    """Lock an execution tree without flushing unrelated caller-owned ORM state.

    Clean callers retain the retrying transaction boundary. Dirty callers may
    proceed only when their staged state cannot affect this Agent tree. A graph
    drift aborts without rollback so the caller remains responsible for its
    pending state and no protected mutation can follow a stale snapshot.
    """
    if not (db.new or db.dirty or db.deleted):
        return await lock_agent_tree(db, root_agent_id)
    with db.no_autoflush:
        before = await read_agent_tree(db, root_agent_id)
        if _pending_tree_state_intersects(db, before):
            raise AgentLifecycleTransactionDirtyError(root_agent_id)
        await acquire_agent_lifecycle_locks(db, before.agent_ids or (root_agent_id,))
        after = await read_agent_tree(db, root_agent_id)
    if after != before:
        raise AgentTreeChangedError(root_agent_id=root_agent_id, attempts=1)
    return after
