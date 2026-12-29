"""Reconcile original provider events without manufacturing another model charge."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.hooks.base import ModelCharge
from app.models.execution_contract import (
    Allocation,
    Attempt,
    ChargeLink,
    CompanyCharge,
    Effect,
    Participant,
    Reservation,
)
from app.models.spend_event import SpendEvent
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.tenancy.company_charges import accounting

from .budget import ZERO, money, release
from .evaluation_receipts import matches_receipt
from .identity import ContractError, Scope, digest
from .periods import drop_holds, guard, post_company


@dataclass(frozen=True, slots=True)
class Evidence:
    outcome: Literal["unknown", "charged", "unsent", "completed"]
    reference: str
    operator: UUID | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Line:
    event_id: UUID
    amount: Decimal
    occurred_on: date
    line_key: str = "single"
    source: str | None = None
    correction_of: UUID | None = None
    model: ModelCharge | None = None
    account: str = "default"
    tokens_cached: int | None = None

    def source_key(self, provider: str) -> str:
        return digest([provider, self.account, self.source or str(self.event_id), self.line_key])

    @classmethod
    def measured(cls, call: ModelCharge) -> "Line":
        if call.cost_usd is None or call.usage_date is None:
            raise ContractError("unmeasured")
        return cls(
            call.event_id,
            Decimal(str(call.cost_usd)).quantize(Decimal("0.00000001")),
            call.usage_date,
            model=call,
        )


@dataclass(frozen=True, slots=True)
class Settlement:
    effect_state: str
    accounting_state: str
    actual: Decimal | None


async def _ledger(
    db: AsyncSession, attempt: Attempt, hold: Reservation, line: Line, direction: int
) -> None:
    tenant = hold.tenant_id
    pk = (tenant, line.event_id)
    company = await db.get(CompanyCharge, pk, with_for_update=True)
    spend = await db.get(SpendEvent, pk, with_for_update=True, populate_existing=True)
    if hold.billing_kind == "company":
        if spend or company:
            raise ContractError("conflicting_event")
        db.add(
            CompanyCharge(
                tenant_id=tenant,
                event_id=line.event_id,
                amount_usd=line.amount,
                occurred_on=line.occurred_on,
                source_kind=hold.provider,
                direction=direction,
            )
        )
        await db.flush()
        await post_company(db, tenant, line.occurred_on, line.amount * direction)
        return
    if company:
        raise ContractError("conflicting_event")
    source = await db.get(Participant, attempt.participant_id)
    if not source:
        raise ContractError("scope_mismatch")
    actor = await db.scalar(
        select(Participant).where(
            (
                Participant.run_id == attempt.run_id
                if attempt.run_id
                else (
                    Participant.retired_run_id == source.retired_run_id
                    if source.retired_run_id
                    else Participant.job_id == source.job_id
                )
            ),
            Participant.request_id == attempt.request_id,
            Participant.parent_path_id.is_(None),
        )
    )
    if not actor:
        raise ContractError("scope_mismatch")
    if not spend:
        call = line.model
        entry = SpendEntry(
            tenant_id=tenant,
            user_id=actor.caller_user_id,
            org_id=actor.org_id,
            agent_id=actor.actor_agent_id,
            date=line.occurred_on,
            event_id=line.event_id,
            model_id=(call.model_id if call else None) or attempt.model_id,
            cost_usd=line.amount * direction,
            tokens_in=call.tokens_in if call else 0,
            tokens_out=call.tokens_out if call else 0,
            request_count=1 if direction > 0 else 0,
        )
        await write_daily_spend(db, [entry])
        spend = await db.get(SpendEvent, pk, with_for_update=True, populate_existing=True)
        if spend:
            spend.purpose = attempt.purpose
    if not spend:
        raise ContractError("missing_receipt")
    payload = spend.payload or {}
    total = spend.cost_usd if spend.settled_at else Decimal(str(payload["cost_usd"]))
    if (
        str(spend.user_id if spend.settled_at else payload.get("user_id"))
        != str(actor.caller_user_id)
        or str(spend.org_id if spend.settled_at else payload.get("org_id")) != str(actor.org_id)
        or str(spend.agent_id if spend.settled_at else payload.get("agent_id"))
        != str(actor.actor_agent_id)
        or str(spend.spent_on if spend.settled_at else payload.get("date")) != str(line.occurred_on)
        or total is None
    ):
        raise ContractError("scope_mismatch")
    assigned = await db.scalar(
        select(func.sum(ChargeLink.amount)).where(
            ChargeLink.tenant_id == tenant, ChargeLink.event_id == line.event_id
        )
    )
    if (assigned or ZERO) + line.amount > total * direction:
        raise ContractError("conflicting_amount")


async def _post(
    db: AsyncSession, attempt: Attempt, hold: Reservation, evidence: Evidence, line: Line
) -> None:
    money(line.amount)
    company = hold.billing_kind == "company"
    if not line.account or not line.line_key:
        raise ContractError("missing_evidence")
    key = line.source_key(hold.provider)
    prior = await db.scalar(
        select(ChargeLink).where(
            ChargeLink.tenant_id == hold.tenant_id, ChargeLink.source_key == key
        )
    )
    if prior:
        if (
            prior.attempt_id,
            prior.amount,
            prior.event_id,
            prior.occurred_on,
            prior.correction_of,
        ) != (attempt.attempt_id, line.amount, line.event_id, line.occurred_on, line.correction_of):
            raise ContractError("conflicting_event")
        return
    if line.correction_of:
        if not evidence.operator or not evidence.reason:
            raise ContractError("missing_evidence")
        original = await db.get(ChargeLink, line.correction_of, with_for_update=True)
        if (
            not original
            or original.attempt_id != attempt.attempt_id
            or original.direction != 1
            or original.occurred_on != line.occurred_on
        ):
            raise ContractError("scope_mismatch")
        refunded = await db.scalar(
            select(func.sum(ChargeLink.amount)).where(
                ChargeLink.correction_of == original.charge_id
            )
        )
        if (refunded or ZERO) + line.amount > original.amount:
            raise ContractError("excess_refund")
    elif hold.state in {"settled", "confirmed"}:
        raise ContractError("already_settled")
    direction = -1 if line.correction_of else 1
    await _ledger(db, attempt, hold, line, direction)
    db.add(
        ChargeLink(
            **Scope(hold.tenant_id, hold.org_id).columns(),
            reservation_id=hold.reservation_id,
            effect_id=attempt.effect_id,
            attempt_id=attempt.attempt_id,
            event_id=line.event_id,
            spend_event_id=None if company else line.event_id,
            company_event_id=line.event_id if company else None,
            ledger_kind="company" if company else "spend",
            amount=line.amount,
            source_key=key,
            line_key=line.line_key,
            direction=direction,
            correction_of=line.correction_of,
            occurred_on=line.occurred_on,
            state="posted",
            evidence_ref=f"{evidence.reference}/{evidence.operator or ''}/{evidence.reason or ''}",
        )
    )
    await db.flush()


async def reconcile(
    db: AsyncSession, attempt_id: UUID, evidence: Evidence, charge_lines: tuple[Line, ...] = ()
) -> Settlement:
    """Trusted provider/operations boundary. Never resends. File completion is independent."""
    async with db.begin_nested():
        attempt = await db.get(Attempt, attempt_id, with_for_update=True, populate_existing=True)
        if not attempt:
            raise ContractError("missing_attempt")
        effect = await db.get(
            Effect, attempt.effect_id, with_for_update=True, populate_existing=True
        )
        hold = await db.scalar(
            select(Reservation)
            .where(Reservation.effect_id == attempt.effect_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not effect or evidence.outcome not in {"unknown", "unsent", "charged", "completed"}:
            raise ContractError("unsupported")
        if evidence.outcome != "unknown" and not evidence.reference.strip():
            raise ContractError("missing_evidence")
        if charge_lines and evidence.outcome != "charged":
            raise ContractError("conflicting_event")
        if evidence.outcome == "unsent" and effect.state == "completed":
            raise ContractError("conflicting_event")
        if not hold or evidence.outcome == "completed":
            if charge_lines or evidence.outcome == "charged":
                raise ContractError("unreserved")
            if evidence.outcome != "unknown":
                if not evidence.reference or not evidence.operator or not evidence.reason:
                    raise ContractError("missing_evidence")
                decision = "completed" if evidence.outcome == "completed" else "canceled"
                ref = f"{evidence.reference}/{evidence.operator}/{evidence.reason}"
                if effect.state not in {"dispatching", "unknown"} and (
                    effect.state != decision or effect.result_ref != ref
                ):
                    raise ContractError("conflicting_event")
                effect.state, effect.result_ref = decision, ref
            elif effect.state == "dispatching":
                effect.state = "unknown"
            if not attempt.ended_at:
                attempt.outcome = effect.state
                attempt.ended_at = datetime.now(UTC)
            await db.flush()
            return Settlement(
                effect.state,
                hold.state if hold else "not_billable",
                hold.actual_amount if hold else None,
            )
        if hold.state == "reserved":
            raise ContractError("unreserved")
        if evidence.outcome == "unknown":
            if hold.state == "dispatching":
                hold.state = "unknown"
            if effect.state == "dispatching":
                effect.state = "unknown"
        elif evidence.outcome == "unsent":
            if not evidence.operator or not evidence.reason or not evidence.reason.strip():
                raise ContractError("missing_evidence")
            proof = f"{evidence.reference}/{evidence.operator}/{evidence.reason}"
            if hold.state == "released" and hold.reconciliation_ref != proof:
                raise ContractError("conflicting_event")
            await release(db, hold, unsent_proof=proof)
            if effect.state in {"dispatching", "unknown"}:
                effect.state = "canceled"
        else:
            if hold.state == "released" or not charge_lines:
                raise ContractError("missing_evidence")
            await guard(db, hold.tenant_id)
            async with accounting(db):
                if (
                    attempt.run_id is None
                    and effect.effect_kind == "paid"
                    and not await matches_receipt(db, attempt, effect, hold, evidence, charge_lines)
                ):
                    if hold.state == "dispatching":
                        hold.state = "unknown"
                    if effect.state == "dispatching":
                        effect.state = "unknown"
                    attempt.outcome = "conflict"
                    attempt.ended_at = attempt.ended_at or datetime.now(UTC)
                    await db.flush()
                    return Settlement("conflict", hold.state, hold.actual_amount)
                if (
                    attempt.run_id is None
                    and effect.effect_kind == "paid"
                    and len(charge_lines) == 1
                    and charge_lines[0].tokens_cached is not None
                    and not charge_lines[0].correction_of
                ):
                    attempt.tokens_cached = charge_lines[0].tokens_cached
                await drop_holds(db, hold.reservation_id)
                for line in sorted(charge_lines, key=lambda item: item.event_id.bytes):
                    await _post(db, attempt, hold, evidence, line)
                total = await db.scalar(
                    select(func.sum(ChargeLink.amount * ChargeLink.direction)).where(
                        ChargeLink.reservation_id == hold.reservation_id
                    )
                )
                if total is None:
                    raise ContractError("missing_receipt")
                hold.actual_amount = total
                pending = await db.scalar(
                    select(ChargeLink.charge_id)
                    .join(
                        SpendEvent,
                        (SpendEvent.event_id == ChargeLink.spend_event_id)
                        & (SpendEvent.tenant_id == ChargeLink.tenant_id),
                    )
                    .where(
                        ChargeLink.reservation_id == hold.reservation_id,
                        SpendEvent.settled_at.is_(None),
                    )
                    .limit(1)
                )
                hold.state = "confirmed" if pending else "settled"
                hold.reconciliation_ref = hold.reconciliation_ref or evidence.reference
                for a in await db.scalars(
                    select(Allocation).where(
                        Allocation.reservation_id == hold.reservation_id,
                        Allocation.released < Allocation.allocated,
                    )
                ):
                    a.released = max(ZERO, a.allocated - total)
                if effect.state in {"unknown", "dispatching"} and not attempt.storage_id:
                    effect.state = "completed"
                    effect.result_ref = evidence.reference
        if effect.state != "dispatching" and not attempt.ended_at:
            attempt.outcome = effect.state
            attempt.ended_at = datetime.now(UTC)
        await db.flush()
        return Settlement(effect.state, hold.state, hold.actual_amount)
