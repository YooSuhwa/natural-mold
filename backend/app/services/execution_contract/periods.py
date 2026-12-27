"""Running totals of a budget period, so a limit check is one conditional UPDATE.

``held`` is what open reservations may still cost and ``posted`` is what was spent. Every writer
updates the rows from the narrowest axis to the company, so two writers cannot deadlock and the
row that a whole company shares is locked last.
"""

from collections.abc import Iterable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, cast
from uuid import UUID, uuid4

from sqlalchemy import case, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import is_postgres
from app.models.execution_contract import Allocation, BudgetPeriod, Reservation
from app.tenancy import limit_usage as limits
from app.tenancy.company_charges import accounting, company_sum

if TYPE_CHECKING:
    from app.services.spend_writer import SpendEntry

    from .budget import Window

AXES = ("item", "bundle", "collaboration", "agent", "user", "org", "tenant")
OPEN = ("reserved", "dispatching", "unknown")
_ORDER = (
    case({axis: index for index, axis in enumerate(AXES)}, value=BudgetPeriod.axis),
    BudgetPeriod.subject_key,
    BudgetPeriod.period_kind != "week",
    BudgetPeriod.period_start,
)


def subject_key(org_id: UUID | None, axis: str, subject: UUID) -> str:
    return f"{org_id}/{subject}" if axis == "user" else str(subject)


async def guard(db: AsyncSession, tenant_id: UUID, *, creating: bool = False) -> None:
    """Take this before any row that counts money, or two writers can wait for each other.

    A new period counts the spending so far, so no spending may commit while one is created.
    """
    if is_postgres(db):
        name = "pg_advisory_xact_lock" if creating else "pg_advisory_xact_lock_shared"
        key = f"llm-period/{tenant_id}"
        await db.execute(text(f"SELECT {name}(hashtextextended(:key, 0))"), {"key": key})


def _identity(tenant_id: UUID, org_id: UUID | None, window: "Window") -> dict[str, object]:
    return {
        "tenant_id": tenant_id,
        "axis": window.axis,
        "subject_key": subject_key(org_id, window.axis, window.subject),
        "period_kind": window.kind,
        "period_start": window.start,
        "currency": "USD",
    }


async def open_periods(
    db: AsyncSession, tenant_id: UUID, org_id: UUID | None, windows: Iterable["Window"]
) -> None:
    """Create the missing rows of ``windows`` with what their subjects already spent."""
    missing = [
        window
        for window in windows
        if not await db.scalar(
            select(BudgetPeriod.period_id).filter_by(**_identity(tenant_id, org_id, window))
        )
    ]
    await guard(db, tenant_id, creating=bool(missing))
    insert = pg_insert if is_postgres(db) else sqlite_insert
    for window in missing:
        posted: object = Decimal(0)
        if window.period:
            start, end = window.period.start, window.period.end
            posted = limits.daily_cost(
                cast(limits.Scope, window.axis), window.subject, window.period, org_id=org_id
            )
            if window.axis == "tenant":
                posted = posted + company_sum(tenant_id, start, end)
        await db.execute(
            insert(BudgetPeriod)
            .values(
                **_identity(tenant_id, org_id, window),
                period_id=uuid4(),
                period_end=window.period.resets_at if window.period else None,
                lifetime_limit=None if window.period else window.cap,
                posted=posted,
            )
            .on_conflict_do_nothing()
        )


async def try_hold(
    db: AsyncSession,
    tenant_id: UUID,
    org_id: UUID | None,
    window: "Window",
    amount: Decimal,
    *,
    cap: Decimal | None,
) -> UUID | None:
    """Add ``amount`` to an open period and return its id, or None when that passes ``cap``."""
    query = update(BudgetPeriod).filter_by(**_identity(tenant_id, org_id, window))
    if cap is not None:
        query = query.where(BudgetPeriod.posted + BudgetPeriod.held + amount <= cap)
    return await db.scalar(
        query.values(held=BudgetPeriod.held + amount)
        .returning(BudgetPeriod.period_id)
        .execution_options(synchronize_session=False)
    )


async def _change(db: AsyncSession, period_id: UUID, **amounts: Decimal) -> None:
    await db.execute(
        update(BudgetPeriod)
        .where(BudgetPeriod.period_id == period_id)
        .values({name: getattr(BudgetPeriod, name) + value for name, value in amounts.items()})
        .execution_options(synchronize_session=False)
    )


async def drop_holds(db: AsyncSession, reservation_id: UUID) -> None:
    """Take an open reservation out of its periods. Call it before its state or scopes change."""
    left = Allocation.allocated - Allocation.released - Allocation.drawn
    async with accounting(db):
        rows = await db.execute(
            select(BudgetPeriod.period_id, left)
            .join(Allocation, Allocation.period_id == BudgetPeriod.period_id)
            .join(Reservation, Reservation.reservation_id == Allocation.reservation_id)
            .where(
                Allocation.reservation_id == reservation_id, Reservation.state.in_(OPEN), left != 0
            )
            .order_by(*_ORDER)
        )
        for period_id, amount in rows.all():
            await _change(db, period_id, held=-amount)


async def draw(db: AsyncSession, reservation_id: UUID, amount: Decimal) -> None:
    """Spend part of a team's reservation, so the same money is not counted twice."""
    left = Allocation.allocated - Allocation.released - Allocation.drawn
    async with accounting(db):
        rows = await db.execute(
            select(BudgetPeriod.period_id, left)
            .join(Allocation, Allocation.period_id == BudgetPeriod.period_id)
            .join(Reservation, Reservation.reservation_id == Allocation.reservation_id)
            .where(
                Allocation.reservation_id == reservation_id, Reservation.state.in_(OPEN), left > 0
            )
            .order_by(*_ORDER)
            .with_for_update(of=Allocation)
        )
        for period_id, available in rows.all():
            part = min(amount, available)
            await _change(db, period_id, held=-part)
            await db.execute(
                update(Allocation)
                .where(
                    Allocation.reservation_id == reservation_id, Allocation.period_id == period_id
                )
                .values(drawn=Allocation.drawn + part)
                .execution_options(synchronize_session=False)
            )


async def _post(
    db: AsyncSession, tenant_id: UUID, totals: dict[tuple[str, str, date], Decimal]
) -> None:
    changes = []
    for (axis, subject, day), amount in totals.items():
        at = datetime.combine(day, time.min, UTC)
        rows = await db.execute(
            select(BudgetPeriod.period_id, *_ORDER).where(
                BudgetPeriod.tenant_id == tenant_id,
                BudgetPeriod.axis == axis,
                BudgetPeriod.subject_key == subject,
                BudgetPeriod.period_kind.in_(("week", "month")),
                BudgetPeriod.period_start <= at,
                BudgetPeriod.period_end > at,
            )
        )
        changes += [(tuple(row[1:]), row[0], amount) for row in rows.all()]
    for _, period_id, amount in sorted(changes, key=lambda change: change[0]):
        await _change(db, period_id, posted=amount)


async def post_spend(db: AsyncSession, entries: Iterable["SpendEntry"]) -> None:
    """Count spending that was just added to the daily totals."""
    totals: dict[tuple[str, str, date], Decimal] = {}
    tenant_id = None
    for entry in entries:
        amount = Decimal(str(entry.cost_usd or 0))
        if not amount:
            continue
        tenant_id = entry.tenant_id
        keys = [("agent", str(entry.agent_id))] if entry.agent_id else []
        if entry.user_id:
            keys += [
                ("user", subject_key(entry.org_id, "user", entry.user_id)),
                ("tenant", str(entry.tenant_id)),
            ]
            keys += [("org", str(entry.org_id))] if entry.org_id else []
        for axis, subject in keys:
            key = (axis, subject, entry.date)
            totals[key] = totals.get(key, Decimal(0)) + amount
    if tenant_id is not None:
        async with accounting(db):
            await _post(db, tenant_id, totals)


async def post_company(db: AsyncSession, tenant_id: UUID, day: date, amount: Decimal) -> None:
    async with accounting(db):
        await _post(db, tenant_id, {("tenant", str(tenant_id), day): amount})


__all__ = [
    "AXES",
    "draw",
    "drop_holds",
    "guard",
    "open_periods",
    "post_company",
    "post_spend",
    "subject_key",
    "try_hold",
]
