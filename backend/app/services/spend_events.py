"""The queue is a wake-up hint. Only committed database rows establish ownership."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import (
    SessionTenant,
    async_session,
    is_postgres,
    platform_session,
    session_tenant,
    tenant_session,
)
from app.models.spend_event import SpendEvent

if TYPE_CHECKING:
    from app.services.spend_writer import SpendEntry

type Maker = Callable[[], AsyncSession] | None


def _payload(entry: SpendEntry) -> dict[str, str | int | None]:
    return {
        "date": entry.date.isoformat(),
        "org_id": str(entry.org_id) if entry.org_id else None,
        "user_id": str(entry.user_id) if entry.user_id else None,
        "agent_id": str(entry.agent_id) if entry.agent_id else None,
        "model_id": str(entry.model_id) if entry.model_id else None,
        "tokens_in": entry.tokens_in,
        "tokens_out": entry.tokens_out,
        "cost_usd": str(entry.cost_usd),
        "request_count": entry.request_count,
    }


def _entry(row: SpendEvent) -> SpendEntry:
    from app.services.spend_writer import SpendEntry

    values = dict(row.payload or {})
    for key in ("org_id", "user_id", "agent_id", "model_id"):
        if values[key]:
            values[key] = UUID(values[key])
    values["date"] = date.fromisoformat(values["date"])
    values["cost_usd"] = Decimal(values["cost_usd"])
    return SpendEntry(tenant_id=row.tenant_id, event_id=row.event_id, **values)


async def stage_in_transaction(db: AsyncSession, entries: Sequence[SpendEntry]) -> None:
    if not entries:
        return
    tenant = entries[0].tenant_id
    if session_tenant(db) not in (None, tenant) or any(e.tenant_id != tenant for e in entries):
        raise ValueError("cannot stage charges outside a single company")
    insert = pg_insert if is_postgres(db) else sqlite_insert
    rows = [
        {"tenant_id": e.tenant_id, "event_id": e.event_id, "payload": _payload(e)}
        for e in sorted(entries, key=lambda e: e.event_id)
    ]
    await db.execute(
        insert(SpendEvent)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["tenant_id", "event_id"])
    )


async def stage(entry: SpendEntry, maker: Maker) -> None:
    async with (
        tenant_session(SessionTenant(entry.tenant_id), maker=maker or async_session) as db,
        db.begin(),
    ):
        await stage_in_transaction(db, [entry])


async def claim(db: AsyncSession, entries: Sequence[SpendEntry]) -> list[SpendEntry]:
    """The first durable payload wins. A rollback also rolls back the receipt."""
    if not entries:
        return []
    tenant = entries[0].tenant_id
    await stage_in_transaction(db, entries)
    rows = await db.scalars(
        select(SpendEvent)
        .where(
            SpendEvent.tenant_id == tenant,
            SpendEvent.event_id.in_([entry.event_id for entry in entries]),
            SpendEvent.settled_at.is_(None),
        )
        .order_by(SpendEvent.event_id)
        .with_for_update()
    )
    claimed = []
    for row in rows:
        entry = _entry(row)
        claimed.append(entry)
        if entry.user_id and entry.agent_id:
            row.user_id = entry.user_id
            row.org_id = entry.org_id
            row.agent_id = entry.agent_id
            row.model_id = entry.model_id
            row.spent_on = entry.date
            row.cost_usd = entry.cost_usd
            row.tokens_in = entry.tokens_in
            row.tokens_out = entry.tokens_out
            row.request_count = entry.request_count
        row.settled_at = datetime.now(UTC)
        row.payload = None
    await db.flush()
    return claimed


async def pending_tenants(maker: Maker) -> list[UUID]:
    async with platform_session("spend.pending_tenants", maker=maker or async_session) as db:
        return list(
            await db.scalars(
                select(SpendEvent.tenant_id).distinct().where(SpendEvent.settled_at.is_(None))
            )
        )


async def pending(tenant: UUID, maker: Maker, size: int) -> list[SpendEntry]:
    async with tenant_session(SessionTenant(tenant), maker=maker or async_session) as db:
        rows = await db.scalars(
            select(SpendEvent)
            .where(SpendEvent.tenant_id == tenant, SpendEvent.settled_at.is_(None))
            .order_by(SpendEvent.attempts, SpendEvent.created_at, SpendEvent.event_id)
            .limit(size)
        )
        return [_entry(row) for row in rows]


async def record_failure(entry: SpendEntry, maker: Maker) -> None:
    """Give later calls in this company a turn while retaining the failed payload."""
    async with (
        tenant_session(SessionTenant(entry.tenant_id), maker=maker or async_session) as db,
        db.begin(),
    ):
        await db.execute(
            update(SpendEvent)
            .where(
                SpendEvent.tenant_id == entry.tenant_id,
                SpendEvent.event_id == entry.event_id,
                SpendEvent.settled_at.is_(None),
            )
            .values(attempts=SpendEvent.attempts + 1)
        )


async def link_usage(
    db: AsyncSession, tenant: UUID, events: Sequence[UUID], usage_id: UUID
) -> None:
    await db.execute(
        update(SpendEvent)
        .where(
            SpendEvent.tenant_id == tenant,
            SpendEvent.event_id.in_(events),
            SpendEvent.usage_id.is_(None),
        )
        .values(usage_id=usage_id)
    )
