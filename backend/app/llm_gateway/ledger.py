"""Record each send, hold its estimate against the limits and settle what it cost.

One logical call on one route is one effect with one reservation. Its sends are the attempts of
that effect. The record never points at a conversation, so it never delays deleting one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import platform_session, tenant_session
from app.execution_digest import digest
from app.hooks.base import ModelCharge
from app.models.execution_contract import (
    Allocation,
    Attempt,
    ChargeLink,
    Effect,
    ExecutionRequest,
    Participant,
    Reservation,
)
from app.models.spend_event import SpendEvent
from app.services.execution_contract import periods
from app.services.execution_contract.budget import Quote, _windows, money, release
from app.services.execution_contract.identity import ContractError, Origin, Scope, fingerprints
from app.services.execution_contract.settlement import Evidence, Line, _post, reconcile
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.team.model_budget import delivery_reservation
from app.tenancy.company_charges import accounting

from .contracts import (
    ONE_HOUR_WRITE,
    BudgetExceeded,
    CallSpec,
    Failure,
    LLMErrorKind,
    LogicalCall,
    Outcome,
    Route,
    RouteCall,
    Ticket,
    Usage,
)
from .receipts import current_event, for_event

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import PreparedRunLease

ZERO = Decimal(0)
UNIT = Decimal("0.00000001")
LONGEST_CALL = timedelta(hours=1)
Mode = Literal["off", "observe", "enforce"]


def price(route: Route, usage: Usage) -> tuple[Decimal, str]:
    """The cost of an answer, and where the number comes from."""
    if usage.provider_cost is not None:
        return usage.provider_cost.quantize(UNIT, ROUND_UP), "provider"
    if route.input_price is None or route.output_price is None:
        return ZERO, "unknown"
    plain = max(0, usage.tokens_in - usage.cache_read - usage.cache_write)
    read = route.input_price if route.cache_read_price is None else route.cache_read_price
    write = route.input_price if route.cache_write_price is None else route.cache_write_price
    hour = min(usage.cache_write_hour, usage.cache_write)
    hour_write = write if route.cache_write_price is None else route.input_price * ONE_HOUR_WRITE
    total = (
        plain * route.input_price
        + usage.cache_read * read
        + (usage.cache_write - hour) * write
        + hour * hour_write
        + usage.tokens_out * route.output_price
    )
    return total.quantize(UNIT, ROUND_UP), "catalog"


def _input_source(attempt: Attempt) -> str:
    """Older pending sends stored only the amount. Zero alone does not establish a free rate."""
    if attempt.cost_source is not None:
        return attempt.cost_source
    return (
        "estimate" if attempt.lost_amount is not None and attempt.lost_amount > ZERO else "unknown"
    )


@dataclass(frozen=True, slots=True)
class _Company:
    tenant_id: UUID
    org_id: UUID | None
    user_id: UUID | None = None


class PostgresLedger:
    def __init__(
        self,
        maker: Callable[[], AsyncSession] | None = None,
        *,
        limits: Mode = "enforce",
        prepared: Callable[[], PreparedRunLease | None] | None = None,
    ) -> None:
        self.maker: Any = maker
        self.limits = limits
        self.prepared = prepared

    @asynccontextmanager
    async def _transaction(self, scope: Scope) -> AsyncIterator[AsyncSession]:
        owner = _Company(scope.tenant_id, scope.org_id)
        async with tenant_session(owner, maker=self.maker) as db, accounting(db):
            yield db
            await db.commit()

    @staticmethod
    def _scope(spec: CallSpec) -> Scope:
        return Scope(spec.tenant_id, spec.org_id if spec.user_id else None)

    async def open(self, call: RouteCall) -> Ticket:
        if self.prepared and call.effect_id is None and call.run_event_id is None:
            lease = self.prepared()
            if lease is not None and call.spec.run_id == lease.binding.run_id:
                call.run_event_id = current_event(None)
        scope = self._scope(call.spec)
        estimate, source = price(call.route, Usage(call.input_tokens))
        async with self._transaction(scope) as db:
            maximum, _ = price(call.route, Usage(call.input_tokens, call.output_tokens))
            if team_id := await delivery_reservation(db, call, maximum):
                call.spec = replace(call.spec, team_reservation_id=team_id)
                call.reservation_id = team_id
            if call.effect_id is None:
                effect = await self._begin(db, scope, call)
            else:
                effect = await db.get_one(Effect, call.effect_id, with_for_update=True)
                if effect.state != "dispatching":
                    raise ContractError("stale")
                if await db.scalar(
                    select(Attempt.attempt_id).where(
                        Attempt.effect_id == effect.effect_id, Attempt.ended_at.is_(None)
                    )
                ):
                    raise ContractError("unconfirmed")
            participant = await db.scalar(
                select(Participant.participant_id).where(
                    Participant.request_id == call.logical.call_id
                )
            )
            attempt = Attempt(
                **scope.columns(),
                effect_id=effect.effect_id,
                participant_id=participant,
                request_id=effect.request_id,
                path_id=effect.path_id,
                attempt_no=call.sends,
                owner_generation=1,
                purpose=call.spec.purpose,
                model_id=call.route.model_id,
                route_key=call.route.key,
                transport=call.route.transport,
                lost_amount=estimate,
                cost_source="estimate" if source == "catalog" else source,
                tokens_in=call.input_tokens,
            )
            db.add(attempt)
            await db.flush()
            if call.spec.team_reservation_id is None:
                call.reservation_id = await self._reserve(db, scope, call, effect, maximum)
            ids = effect.effect_id, attempt.attempt_id
        if receipt := for_event(call.run_event_id):
            receipt.gateway = True
        call.effect_id = ids[0]
        call.logical.opened = True
        return Ticket(ids[1], estimate)

    async def _begin(self, db: AsyncSession, scope: Scope, call: RouteCall) -> Effect:
        spec, route, call_id = call.spec, call.route, call.logical.call_id
        plan = digest([route.key, route.rate_version])
        if not call.logical.opened:
            await self._request(db, scope, call, plan)
        effect = Effect(
            **scope.columns(),
            request_id=call_id,
            path_id=call_id,
            call_id=str(call_id),
            slot_key=route.key,
            effect_kind="model",
            item_key=f"team/{spec.team_reservation_id}" if spec.team_reservation_id else "single",
            args_digest=digest([str(call_id), spec.purpose]),
            plan_digest=plan,
            idempotency_class="none",
            state="dispatching",
        )
        db.add(effect)
        await db.flush()
        return effect

    async def _request(self, db: AsyncSession, scope: Scope, call: RouteCall, plan: str) -> None:
        spec, call_id = call.spec, call.logical.call_id
        target = spec.agent_id or spec.user_id or spec.tenant_id
        source_id = str(spec.run_id or call_id)
        origin = Origin(
            scope, spec.source_kind, spec.user_id or spec.tenant_id, target, str(call_id)
        )
        version, value = next(iter(fingerprints(str(call_id)).items()))
        db.add(
            ExecutionRequest(
                **scope.columns(),
                request_id=call_id,
                source_kind=spec.source_kind,
                source_id=source_id,
                origin_run_id=spec.origin_run_id,
                caller_user_id=spec.user_id if scope.org_id else None,
                target_id=target,
                revision=1,
                accept_key=origin.key(),
                input_digest=value,
                digest_key_version=version,
                config_digest=plan,
                deadline=datetime.now(UTC) + LONGEST_CALL,
                timezone="UTC",
                state="running",
            )
        )
        await db.flush()
        person = spec.user_id if scope.org_id else None
        db.add(
            Participant(
                **scope.columns(),
                request_id=call_id,
                job_id=call_id,
                path_id=call_id,
                run_source=spec.source_kind,
                invoker_type="user" if person else "system",
                caller_user_id=person,
                actor_agent_id=spec.agent_id,
                billing_scope="member" if person else "company",
                policy_version=plan,
            )
        )
        await db.flush()

    async def _reserve(
        self, db: AsyncSession, scope: Scope, call: RouteCall, effect: Effect, amount: Decimal
    ) -> UUID:
        route = call.route
        billing: Literal["company", "member"] = "member" if scope.org_id else "company"
        previous: dict[UUID, Allocation] = {}
        if call.effect_id is None:
            hold = Reservation(
                **scope.columns(),
                effect_id=effect.effect_id,
                billing_kind=billing,
                provider=route.provider,
                rate_version=route.rate_version,
                quote_kind="estimate",
                state="dispatching",
            )
            db.add(hold)
        else:
            hold = await db.get_one(Reservation, call.reservation_id, with_for_update=True)
            if hold.effect_id != effect.effect_id or hold.state != "dispatching":
                raise ContractError("unreserved")
            allocations = await db.scalars(
                select(Allocation).where(Allocation.reservation_id == hold.reservation_id)
            )
            previous = {a.period_id: a for a in allocations}
        hold.max_amount = (hold.actual_amount or ZERO) + amount
        await db.flush()
        if self.limits == "off":
            return hold.reservation_id
        quote = Quote(amount, route.rate_version, route.provider, billing)
        windows = [
            window
            for window in await _windows(
                db,
                effect,
                quote,
                datetime.now(UTC),
                model_lease=self.prepared() if self.prepared else None,
            )
            if window.cap is not None
        ]
        windows.sort(
            key=lambda w: (periods.AXES.index(w.axis), w.subject.bytes, w.kind != "week", w.start)
        )
        await periods.open_periods(db, scope.tenant_id, scope.org_id, windows)
        for window in windows:
            cap = window.cap if self.limits == "enforce" else None
            period = await periods.try_hold(
                db, scope.tenant_id, scope.org_id, window, amount, cap=cap
            )
            if period is None:
                raise BudgetExceeded(window.axis)
            if allocation := previous.get(period):
                allocation.allocated = allocation.drawn + amount
                allocation.released = ZERO
                continue
            db.add(
                Allocation(
                    **scope.columns(),
                    reservation_id=hold.reservation_id,
                    period_id=period,
                    allocated=amount,
                )
            )
        await db.flush()
        return hold.reservation_id

    async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> Decimal | None:
        scope = self._scope(call.spec)
        async with self._transaction(scope) as db:
            attempt = await db.get_one(Attempt, ticket.attempt_id, with_for_update=True)
            if attempt.ended_at is not None:
                return None
            failure, usage = outcome.failure, outcome.usage
            attempt.first_token_ms = outcome.first_token_ms
            attempt.latency_ms = outcome.latency_ms
            if failure is not None:
                attempt.error_kind = failure.kind.value
                attempt.http_status = failure.status
                attempt.provider_request_id = failure.request_id
            amount, source = None, "unknown"
            if usage is not None or outcome.state == "success":
                estimated = usage is None or outcome.estimated
                usage = usage or Usage(call.input_tokens)
                amount, source = price(call.route, usage)
                attempt.tokens_in, attempt.tokens_out = usage.tokens_in, usage.tokens_out
                attempt.tokens_cached = usage.cache_read
                attempt.response_model = usage.response_model
                attempt.cost_source = "estimate" if estimated and source == "catalog" else source
                attempt.lost_amount = None
            elif failure is None or failure.sent == "no":
                attempt.lost_amount = None
                attempt.cost_source = None
                attempt.tokens_in = None
            if not outcome.final:
                attempt.ended_at, attempt.outcome = datetime.now(UTC), outcome.state
                if not call.spec.team_reservation_id:
                    await self._before_retry(db, call, attempt)
                return None
            day = datetime.now(UTC).date()
            total = await self._settle(db, call, attempt, amount, usage, outcome.state, day=day)
        receipt = for_event(call.run_event_id)
        if receipt and amount is not None and usage is not None:
            receipt.usage = usage
            receipt.charge = ModelCharge(
                receipt.event_id,
                usage.tokens_in,
                usage.tokens_out,
                float(amount) if source != "unknown" else None,
                call.route.model_id,
                day,
                gateway_booked=True,
                team_reservation_id=call.spec.team_reservation_id,
            )
        return total

    @staticmethod
    async def _before_retry(db: AsyncSession, call: RouteCall, attempt: Attempt) -> None:
        """Post this send before the wait. The next send must qualify for a fresh hold."""
        hold = await db.get_one(Reservation, call.reservation_id, with_for_update=True)
        if hold.effect_id != attempt.effect_id or hold.state != "dispatching":
            raise ContractError("unreserved")
        await periods.guard(db, hold.tenant_id)
        await periods.drop_holds(db, hold.reservation_id)
        cost = attempt.lost_amount
        if cost is not None:
            event = attempt.attempt_id
            attempt.cost_source = _input_source(attempt)
            line = Line(
                event,
                cost,
                datetime.now(UTC).date(),
                model=ModelCharge(event, call.input_tokens, 0, float(cost), call.route.model_id),
            )
            await _post(db, attempt, hold, Evidence("charged", str(event)), line)
            await db.execute(
                update(SpendEvent)
                .where(SpendEvent.tenant_id == hold.tenant_id, SpendEvent.event_id == event)
                .values(purpose=call.spec.purpose, cost_source=attempt.cost_source)
            )
            hold.actual_amount = (hold.actual_amount or ZERO) + cost
        for allocation in await db.scalars(
            select(Allocation).where(Allocation.reservation_id == hold.reservation_id)
        ):
            remaining = allocation.allocated - allocation.released - allocation.drawn
            allocation.drawn += min(cost or ZERO, remaining)
            allocation.released = allocation.allocated - allocation.drawn

    async def abandon(self, call: RouteCall, failure: Failure) -> Decimal | None:
        if call.effect_id is None:
            return None
        state = "cancelled" if failure.kind is LLMErrorKind.CANCELLED else "failed"
        async with self._transaction(self._scope(call.spec)) as db:
            attempt = await db.scalar(
                select(Attempt)
                .where(Attempt.effect_id == call.effect_id)
                .order_by(Attempt.attempt_no.desc())
                .limit(1)
                .with_for_update()
            )
            if attempt is None:
                return None
            if attempt.ended_at is None and attempt.attempt_no == call.sends:
                attempt.lost_amount = None
                attempt.cost_source = None
                attempt.tokens_in = None
                attempt.error_kind = failure.kind.value
            return await self._settle(db, call, attempt, None, None, state)

    async def _settle(
        self,
        db: AsyncSession,
        call: RouteCall,
        attempt: Attempt,
        amount: Decimal | None,
        usage: Usage | None,
        state: str,
        *,
        day: date | None = None,
    ) -> Decimal | None:
        """Bill the answer, and the sends whose end is unknown at their input estimate."""
        await db.flush()
        effect = await db.get_one(Effect, attempt.effect_id, with_for_update=True)
        if effect.state != "dispatching":
            return None
        today = day or datetime.now(UTC).date()
        lost = await db.execute(
            select(Attempt, ChargeLink)
            .outerjoin(
                ChargeLink,
                (ChargeLink.effect_id == Attempt.effect_id)
                & (ChargeLink.event_id == Attempt.attempt_id),
            )
            .where(Attempt.effect_id == attempt.effect_id, Attempt.lost_amount.is_not(None))
        )
        previous: ChargeLink | None = None
        charges: list[tuple[UUID, Decimal, Usage, str]] = []
        for sent, posted in lost:
            sent.cost_source = _input_source(sent)
            if posted is not None:
                previous = posted
            elif sent.lost_amount is not None:
                used = Usage(sent.tokens_in if sent.tokens_in is not None else call.input_tokens)
                charges.append((sent.attempt_id, sent.lost_amount, used, sent.cost_source))
        if amount is not None and usage is not None:
            event = call.run_event_id or attempt.attempt_id
            charges.append((event, amount, usage, attempt.cost_source or "unknown"))
        hold = await db.scalar(
            select(Reservation).where(Reservation.effect_id == effect.effect_id).with_for_update()
        )
        if hold is None:
            await self._team_spend(db, call.spec, call.route, charges, today)
        elif charges:
            lines = tuple(
                Line(
                    event,
                    cost,
                    today,
                    model=ModelCharge(
                        event, used.tokens_in, used.tokens_out, float(cost), call.route.model_id
                    ),
                )
                for event, cost, used, _ in charges
            )
            await reconcile(
                db, attempt.attempt_id, Evidence("charged", str(attempt.attempt_id)), lines
            )
        elif previous:
            await reconcile(
                db,
                previous.attempt_id,
                Evidence("charged", str(previous.attempt_id)),
                (Line(previous.event_id, previous.amount, previous.occurred_on),),
            )
        else:
            await release(db, hold, unsent_proof=f"llm/{attempt.error_kind}")
        for event, _, _, source in charges:
            await db.execute(
                update(SpendEvent)
                .where(SpendEvent.tenant_id == call.spec.tenant_id, SpendEvent.event_id == event)
                .values(purpose=call.spec.purpose, cost_source=source)
            )
        effect.state = "completed" if charges or previous else "canceled"
        attempt.outcome = state
        attempt.ended_at = attempt.ended_at or datetime.now(UTC)
        request = await db.get_one(ExecutionRequest, effect.request_id, with_for_update=True)
        request.state = {"success": "succeeded", "cancelled": "canceled"}.get(state, "failed")
        if hold is not None:
            return hold.actual_amount or ZERO
        return sum((cost for _, cost, _, _ in charges), Decimal(0))

    @staticmethod
    async def _team_spend(
        db: AsyncSession,
        spec: CallSpec,
        route: Route,
        charges: Sequence[tuple[UUID, Decimal, Usage, str]],
        day: date,
    ) -> None:
        """A team already holds the most its member may spend, so spend from that."""
        if spec.team_reservation_id is None:
            raise ContractError("unreserved")
        entries = [
            SpendEntry(
                tenant_id=spec.tenant_id,
                user_id=spec.user_id,
                org_id=spec.org_id,
                agent_id=spec.agent_id,
                date=day,
                event_id=event,
                model_id=route.model_id,
                cost_usd=money(cost),
                tokens_in=used.tokens_in,
                tokens_out=used.tokens_out,
                request_count=1,
            )
            for event, cost, used, _ in charges
        ]
        if entries:
            await periods.guard(db, spec.tenant_id)
            await periods.draw(db, spec.team_reservation_id, sum((c[1] for c in charges), ZERO))
            await write_daily_spend(db, entries)

    async def reap(self, *, now: datetime | None = None, limit: int = 100) -> int:
        """Settle the sends of a process that died, at the estimate each one was opened with."""
        now = now or datetime.now(UTC)
        async with platform_session("llm.abandoned_calls", maker=self.maker) as db, accounting(db):
            rows = (
                await db.execute(
                    select(Effect.effect_id, Effect.tenant_id, Effect.org_id)
                    .join(ExecutionRequest, ExecutionRequest.request_id == Effect.request_id)
                    .where(
                        Effect.effect_kind == "model",
                        Effect.state == "dispatching",
                        ExecutionRequest.deadline < now,
                    )
                    .order_by(ExecutionRequest.deadline)
                    .limit(limit)
                )
            ).all()
        settled = 0
        for effect_id, tenant_id, org_id in rows:
            async with self._transaction(Scope(tenant_id, org_id)) as db:
                settled += await self._reap_one(db, effect_id)
        return settled

    async def _reap_one(self, db: AsyncSession, effect_id: UUID) -> bool:
        effect = await db.get(Effect, effect_id, with_for_update={"skip_locked": True})
        if effect is None or effect.state != "dispatching":
            return False
        latest = (
            select(Attempt.attempt_id)
            .where(Attempt.effect_id == effect_id)
            .order_by(Attempt.attempt_no.desc())
            .limit(1)
            .scalar_subquery()
        )
        attempt = await db.scalar(
            select(Attempt).where(Attempt.attempt_id == latest).with_for_update(skip_locked=True)
        )
        if attempt is None:
            return False
        person = await db.get_one(Participant, attempt.participant_id)
        hold = await db.scalar(select(Reservation).where(Reservation.effect_id == effect_id))
        team_id = None
        if hold is None and effect.item_key.startswith("team/"):
            team_id = UUID(effect.item_key.removeprefix("team/"))
            hold = await db.get(Reservation, team_id)
        if hold is None:
            attempt.outcome, attempt.ended_at = "unknown", attempt.ended_at or datetime.now(UTC)
            attempt.cost_source, effect.state = "unknown", "completed"
            return True
        spec = CallSpec(
            attempt.purpose or "llm_system",
            effect.tenant_id,
            effect.org_id,
            person.caller_user_id,
            person.actor_agent_id,
            team_reservation_id=team_id,
        )
        route = Route(hold.provider, "", "", model_id=attempt.model_id)
        call = RouteCall(LogicalCall(effect.request_id, opened=True), spec, route, 0, 0)
        attempt.error_kind = attempt.error_kind or "worker_lost"
        await self._settle(db, call, attempt, None, None, "unknown")
        return True


__all__ = ["LONGEST_CALL", "PostgresLedger", "price"]
