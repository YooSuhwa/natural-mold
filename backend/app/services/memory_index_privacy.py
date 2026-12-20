"""Remove derived recall data without changing the original or its retention clock."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.memory_scope import disabled_memory_owners
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.models.memory import MemoryEmbedding, MemoryRecord
from app.models.user import User


async def lock_preferences(
    db: AsyncSession, owners: Collection[UUID], *, changing: bool = False
) -> None:
    """Serialize publication against the first opt-out too, before settings exist."""
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(
            select(User.id)
            .where(User.id.in_(owners))
            .order_by(User.id)
            .with_for_update(key_share=changing, read=not changing)
        )


async def clear_disabled(
    db: AsyncSession,
    tenant_id: UUID,
    org_id: UUID,
    *,
    actor: OrgContext | None = None,
    record_ids: Collection[UUID] | None = None,
) -> bool:
    """Preference changes skip concurrent edits. A later sweep waits for any that remain."""
    conditions = [
        MemoryRecord.tenant_id == tenant_id,
        MemoryRecord.org_id == org_id,
        MemoryRecord.user_id.in_(disabled_memory_owners()),
    ]
    if actor is not None:
        conditions.append(private_scope_predicate(MemoryRecord, actor))
    if record_ids is not None:
        conditions.append(MemoryRecord.id.in_(record_ids))
    linked = (MemoryEmbedding.record_id == MemoryRecord.id) & same_private_scope(
        MemoryEmbedding, MemoryRecord
    )
    tokens = or_(
        MemoryRecord.search_tokens.is_not(None), MemoryRecord.search_tokens_analyzer.is_not(None)
    )
    changed = False
    while True:
        ids = list(
            await db.scalars(
                select(MemoryRecord.id)
                .where(*conditions, or_(tokens, select(MemoryEmbedding.id).where(linked).exists()))
                .order_by(MemoryRecord.id)
                .limit(500)
                .with_for_update(skip_locked=actor is not None)
            )
        )
        if not ids:
            return changed
        selected = [*conditions, MemoryRecord.id.in_(ids)]
        await db.execute(
            delete(MemoryEmbedding)
            .where(
                MemoryEmbedding.record_id.in_(ids),
                select(MemoryRecord.id).where(*selected, linked).exists(),
            )
            .execution_options(synchronize_session="fetch")
        )
        await db.execute(
            update(MemoryRecord)
            .where(*selected, tokens)
            .values(
                search_tokens=None, search_tokens_analyzer=None, updated_at=MemoryRecord.updated_at
            )
            .execution_options(synchronize_session="fetch")
        )
        changed = True
        if len(ids) < 500:
            return True
