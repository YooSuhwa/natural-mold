"""Serialize fresh budget decisions on shared period rows, including the first use."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.models.agent import Agent
from app.models.execution_contract import (
    Allocation,
    BudgetPeriod,
    ChargeLink,
    Effect,
    ExecutionRequest,
    Participant,
    Reservation,
)
from app.models.organization import OrganizationMember
from app.models.spend_event import SpendEvent
from app.tenancy import limit_usage as limits
from app.tenancy.company_charges import accounting, company_sum

from .identity import ContractError, Scope
from .periods import AXES, drop_holds, guard, open_periods, subject_key

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import PreparedRunLease

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Quote:
    maximum: Decimal
    rate_version: str
    provider: str
    billing: Literal["company", "member"] = "member"
    quote_id: UUID | None = None
    expires: datetime | None = None


@dataclass(frozen=True, slots=True)
class Lifetime:
    axis: Literal["collaboration", "bundle", "item"]
    subject: UUID
    start: datetime
    limit: Decimal


@dataclass(frozen=True, slots=True)
class Window:
    axis: str
    subject: UUID
    start: datetime
    cap: Decimal | None
    period: limits.Period | None = None

    @property
    def kind(self) -> str:
        return self.period.kind if self.period else "lifetime"


def money(amount: Decimal) -> Decimal:
    if (
        not amount.is_finite()
        or amount < 0
        or amount >= Decimal("1e12")
        or amount.quantize(Decimal("0.00000001")) != amount
    ):
        raise ContractError("invalid_amount")
    return amount


def _limit(value: object) -> Decimal | None:
    cap = limits.decimal_limit(value)
    if value is not None and cap is None:
        raise ContractError("unknown_limit")
    return cap


async def _archived_model(
    db: AsyncSession, row: Effect, actor: Participant, lease: "PreparedRunLease | None"
) -> bool:
    """Only the model call of the exact live lease can finish after archiving."""
    from app.authz.org_context import OrgContext
    from app.authz.organization_execution_gateway import acquire_execution_proof

    if lease is None or row.effect_kind != "model":
        return False
    binding = lease.binding
    if binding.independent_job or binding.room_context is not None:
        return False
    if (row.tenant_id, row.org_id, actor.caller_user_id, actor.actor_agent_id) != (
        binding.tenant_id,
        binding.org_id,
        binding.user_id,
        binding.agent_id,
    ):
        return False
    request = await db.get(ExecutionRequest, row.request_id)
    if not request or (request.source_kind, request.source_id) != ("llm_run", str(binding.run_id)):
        return False
    context = OrgContext(
        org_id=binding.org_id, tenant_id=binding.tenant_id, user_id=binding.user_id
    )
    proof = await acquire_execution_proof(db, context, lease=lease)
    return proof.archived_bypass


async def _windows(
    db: AsyncSession,
    row: Effect,
    quote: Quote,
    now: datetime,
    *,
    model_lease: "PreparedRunLease | None" = None,
) -> list[Window]:
    tenant = await limits.load_tenant(db, row.tenant_id)
    if not tenant or tenant.status != "active":
        raise ContractError("denied")
    month = limits.period_of(tenant.settings, now)
    week = limits.period_of(tenant.settings, now, kind="week")
    result = [
        Window(
            "tenant",
            tenant.id,
            month.starts_at,
            _limit(tenant.limits.get("monthly_spend_limit")),
            month,
        )
    ]
    if quote.billing == "company":
        return result
    actor = await db.scalar(
        select(Participant)
        .where(Participant.request_id == row.request_id, Participant.parent_path_id.is_(None))
        .order_by(Participant.created_at)
        .limit(1)
    )
    if not actor or not row.org_id or actor.org_id != row.org_id:
        raise ContractError("scope_mismatch")
    org = await limits.load_org(db, row.org_id)
    member = await db.get(
        OrganizationMember, (row.org_id, actor.caller_user_id), populate_existing=True
    )
    if not org or org.tenant_id != row.tenant_id or not member or member.status != "active":
        raise ContractError("denied")
    if org.status != "active" and not (
        org.status == "archived" and await _archived_model(db, row, actor, model_lease)
    ):
        raise ContractError("denied")
    result.append(Window("org", org.id, month.starts_at, org.monthly_spend_limit, month))
    for period, cap, key in (
        (week, member.weekly_spend_limit, "default_member_weekly_limit"),
        (month, member.monthly_spend_limit, "default_member_limit"),
    ):
        result.append(
            Window(
                "user",
                member.user_id,
                period.starts_at,
                cap if cap is not None else _limit(org.settings.get(key)),
                period,
            )
        )
    if actor.actor_agent_id:
        agent = await db.get(Agent, actor.actor_agent_id, populate_existing=True)
        if not agent or agent.tenant_id != row.tenant_id:
            raise ContractError("scope_mismatch")
        result.append(Window("agent", agent.id, month.starts_at, agent.monthly_spend_limit, month))
    return result


async def _lock(db: AsyncSession, row: Effect, window: Window) -> BudgetPeriod:
    identity = {
        "tenant_id": row.tenant_id,
        "axis": window.axis,
        "subject_key": subject_key(row.org_id, window.axis, window.subject),
        "period_kind": window.kind,
        "period_start": window.start,
        "currency": "USD",
    }
    period = (
        await db.scalars(
            select(BudgetPeriod)
            .filter_by(**identity)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    if not window.period and period.lifetime_limit != window.cap:
        raise ContractError("stale")
    return period


async def _used(
    db: AsyncSession, row: Effect, window: Window, period: BudgetPeriod, exclude: UUID
) -> Decimal:
    remaining = Allocation.allocated - Allocation.released
    if window.period:
        remaining = remaining - Allocation.drawn
    outstanding = (
        select(func.coalesce(func.sum(remaining), 0))
        .join(Reservation, Reservation.reservation_id == Allocation.reservation_id)
        .where(
            Allocation.period_id == period.period_id,
            Reservation.tenant_id == row.tenant_id,
            Reservation.state.in_(("reserved", "dispatching", "unknown")),
            Reservation.reservation_id != exclude,
        )
        .scalar_subquery()
    )
    posted = (
        select(func.coalesce(func.sum(ChargeLink.amount * ChargeLink.direction), 0))
        .join(Allocation, Allocation.reservation_id == ChargeLink.reservation_id)
        .where(
            Allocation.period_id == period.period_id,
            ChargeLink.tenant_id == row.tenant_id,
            Allocation.allocated > Allocation.released,
        )
    )
    if not window.period:
        return Decimal(str(await db.scalar(select(outstanding + posted.scalar_subquery()))))
    current = window.period
    pending = posted.join(
        SpendEvent,
        (ChargeLink.spend_event_id == SpendEvent.event_id)
        & (SpendEvent.tenant_id == row.tenant_id),
    ).where(SpendEvent.settled_at.is_(None))
    amount = limits.daily_cost(
        cast(limits.Scope, window.axis), window.subject, current, org_id=row.org_id
    )
    from app.team.accounting import preposted

    overlap = preposted(row.tenant_id, period.period_id, current.start, current.end, exclude)
    total = amount + outstanding + pending.scalar_subquery() - overlap
    if window.axis == "tenant":
        total = total + company_sum(row.tenant_id, current.start, current.end)
    return Decimal(str(await db.scalar(select(total))))


async def _allocate(
    db: AsyncSession,
    row: Effect,
    hold: Reservation,
    quote: Quote,
    scopes: tuple[Lifetime, ...],
    now: datetime,
) -> None:
    windows = await _windows(db, row, quote, now)
    for extra in scopes:
        windows.append(Window(extra.axis, extra.subject, utc(extra.start), money(extra.limit)))
    if quote.expires and utc(quote.expires) <= now:
        raise ContractError("expired")
    async with accounting(db):
        ordered = sorted(
            windows, key=lambda w: (AXES.index(w.axis), w.subject.bytes, w.kind != "week", w.start)
        )
        await open_periods(db, row.tenant_id, row.org_id, ordered)
        locked = [(w, await _lock(db, row, w)) for w in ordered]
        if await db.scalar(
            select(Reservation.reservation_id)
            .where(
                Reservation.tenant_id == row.tenant_id,
                Reservation.provider == quote.provider,
                Reservation.actual_amount > Reservation.max_amount,
                Reservation.quote_kind == "fixed",
            )
            .limit(1)
        ):
            raise ContractError("provider_stopped")
        if windows[: len(locked) - len(scopes)] != await _windows(db, row, quote, now):
            raise ContractError("stale")
        for w, period in locked:
            if (
                w.cap is not None
                and await _used(db, row, w, period, hold.reservation_id) + quote.maximum > w.cap
            ):
                raise ContractError("budget_exceeded")
        existing = (
            await db.scalars(
                select(Allocation).where(Allocation.reservation_id == hold.reservation_id)
            )
        ).all()
        await drop_holds(db, hold.reservation_id)
        by_id = {a.period_id: a for a in existing}
        for old in existing:
            old.released = old.allocated
        for _, period in locked:
            allocation = by_id.get(period.period_id)
            if not allocation:
                allocation = Allocation(
                    **Scope(row.tenant_id, row.org_id).columns(),
                    reservation_id=hold.reservation_id,
                    period_id=period.period_id,
                )
                db.add(allocation)
                by_id[period.period_id] = allocation
            allocation.allocated = quote.maximum
            allocation.released = allocation.drawn = ZERO
            period.held = BudgetPeriod.held + quote.maximum
        await db.flush()


async def reserve(
    db: AsyncSession,
    effect_ref: Effect,
    quote: Quote,
    scopes: tuple[Lifetime, ...] = (),
    *,
    now: datetime | None = None,
    renew: bool = False,
) -> Reservation:
    """The caller owns the transaction. Renew only with a fresh approved quote."""
    Scope(effect_ref.tenant_id, effect_ref.org_id).require_effect(effect_ref.effect_kind)
    if not effect_ref.org_id and quote.billing != "company":
        raise ContractError("unsupported")
    money(quote.maximum)
    if not quote.rate_version or not quote.provider:
        raise ContractError("unknown_price")
    row = (
        await db.scalars(
            select(Effect)
            .where(Effect.effect_id == effect_ref.effect_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    hold = await db.scalar(
        select(Reservation)
        .where(Reservation.effect_id == row.effect_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if hold:
        if hold.provider != quote.provider or hold.billing_kind != quote.billing:
            raise ContractError("stale")
        if not renew:
            if (hold.max_amount, hold.rate_version, hold.quote_id) != (
                quote.maximum,
                quote.rate_version,
                quote.quote_id,
            ):
                raise ContractError("stale")
            if (utc(hold.expires_at) if hold.expires_at else None) != (
                utc(quote.expires) if quote.expires else None
            ):
                raise ContractError("stale")
            if hold.state == "reserved":
                current = await _lifetime_scopes(db, hold)
                expected = {Lifetime(s.axis, s.subject, utc(s.start), s.limit) for s in scopes}
                if set(current) != expected:
                    raise ContractError("stale")
            return hold
        if hold.state != "reserved" or not quote.quote_id or hold.quote_id == quote.quote_id:
            raise ContractError("stale")
    if row.state != "planned":
        raise ContractError("stale")
    async with db.begin_nested():
        if not hold:
            hold = Reservation(
                **Scope(row.tenant_id, row.org_id).columns(),
                effect_id=row.effect_id,
                billing_kind=quote.billing,
                provider=quote.provider,
            )
            db.add(hold)
        hold.max_amount = quote.maximum
        hold.rate_version = quote.rate_version
        hold.quote_id = quote.quote_id
        hold.expires_at = quote.expires
        await db.flush()
        await _allocate(db, row, hold, quote, scopes, now or datetime.now(UTC))
    return hold


async def reserve_bundle(
    db: AsyncSession, items: list[tuple[Effect, Quote, tuple[Lifetime, ...]]]
) -> list[Reservation]:
    if len({(row.tenant_id, row.org_id) for row, _, _ in items}) != 1 or len(
        {row.effect_id for row, _, _ in items}
    ) != len(items):
        raise ContractError("scope_mismatch")
    async with db.begin_nested():
        ids = [item.effect_id for item, _, _ in items]
        await db.execute(
            select(Effect.effect_id)
            .where(Effect.effect_id.in_(ids))
            .order_by(Effect.effect_id)
            .with_for_update()
        )
        await db.execute(
            select(Reservation.reservation_id)
            .where(Reservation.effect_id.in_(ids))
            .order_by(Reservation.effect_id)
            .with_for_update()
        )
        now = datetime.now(UTC)
        async with accounting(db):
            windows = [
                window for row, quote, _ in items for window in await _windows(db, row, quote, now)
            ]
            await open_periods(db, items[0][0].tenant_id, items[0][0].org_id, windows)
        locked = {
            row.effect_id: await reserve(db, row, quote, scopes, now=now)
            for row, quote, scopes in sorted(items, key=lambda item: item[0].effect_id.bytes)
        }
        return [locked[key] for key in ids]


async def _lifetime_scopes(db: AsyncSession, hold: Reservation) -> list[Lifetime]:
    scopes = []
    async with accounting(db):
        periods = await db.scalars(
            select(BudgetPeriod)
            .join(Allocation, Allocation.period_id == BudgetPeriod.period_id)
            .where(
                Allocation.reservation_id == hold.reservation_id,
                BudgetPeriod.period_kind == "lifetime",
                Allocation.allocated > Allocation.released,
            )
        )
        for period in periods:
            if period.lifetime_limit is None:
                raise ContractError("unknown_limit")
            scopes.append(
                Lifetime(
                    cast(Any, period.axis),
                    UUID(period.subject_key),
                    utc(period.period_start),
                    period.lifetime_limit,
                )
            )
    return scopes


async def before_send(
    db: AsyncSession, row: Effect, hold: Reservation, *, now: datetime | None = None
) -> None:
    Scope(row.tenant_id, row.org_id).require_effect(row.effect_kind)
    if hold.state != "reserved" or hold.effect_id != row.effect_id:
        raise ContractError("unreserved")
    scopes = await _lifetime_scopes(db, hold)
    quote = Quote(
        hold.max_amount,
        hold.rate_version,
        hold.provider,
        cast(Any, hold.billing_kind),
        hold.quote_id,
        hold.expires_at,
    )
    await _allocate(db, row, hold, quote, tuple(scopes), now or datetime.now(UTC))
    hold.state = "dispatching"


async def release(db: AsyncSession, hold: Reservation, *, unsent_proof: str | None = None) -> None:
    await db.refresh(hold, with_for_update=True)
    if hold.state == "released":
        return
    if hold.state != "reserved" and not (unsent_proof and hold.state in {"unknown", "dispatching"}):
        raise ContractError("unconfirmed")
    await guard(db, hold.tenant_id)
    await drop_holds(db, hold.reservation_id)
    hold.state = "released"
    hold.reconciliation_ref = unsent_proof
    for a in await db.scalars(
        select(Allocation).where(Allocation.reservation_id == hold.reservation_id)
    ):
        a.released = a.allocated
    await db.flush()
