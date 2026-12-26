"""Use the committed delivery quote for exactly the model step receiving its messages."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.scoping import private_scope_predicate
from app.llm_gateway.contracts import BudgetExceeded, RouteCall
from app.models.execution_contract import Allocation, Attempt, Effect, Participant, Reservation
from app.models.model import Model
from app.models.team import Delivery

if TYPE_CHECKING:
    from app.chat_recovery.fence import RunFence


@dataclass(frozen=True, slots=True)
class Incoming:
    fence: RunFence
    messages: frozenset[UUID]


_incoming: ContextVar[Incoming | None] = ContextVar("team_model_input", default=None)


@contextmanager
def team_input(fence: RunFence, messages: frozenset[UUID]) -> Iterator[None]:
    token = _incoming.set(Incoming(fence, messages))
    try:
        yield
    finally:
        _incoming.reset(token)


async def delivery_reservation(db: AsyncSession, call: RouteCall, maximum: Decimal) -> UUID | None:
    """Check the reservation and the receiving run again at the send boundary."""
    spec, route = call.spec, call.route
    if spec.purpose not in ("chat", "trigger", "api", "chat_refusal_retry"):
        if spec.team_reservation_id:
            raise BudgetExceeded("team")
        return None
    incoming = _incoming.get()
    if not incoming and not spec.team_reservation_id:
        return None
    if not spec.org_id or not spec.user_id or not spec.run_id:
        raise BudgetExceeded("team")
    query = (
        select(Reservation)
        .join(Effect, Effect.effect_id == Reservation.effect_id)
        .join(
            Participant,
            (Participant.request_id == Effect.request_id) & (Participant.path_id == Effect.path_id),
        )
        .where(
            Participant.caller_user_id == spec.user_id,
            Participant.run_id.is_(None) | (Participant.run_id == spec.run_id),
            Participant.tenant_id == spec.tenant_id,
            Participant.org_id == spec.org_id,
            Reservation.tenant_id == spec.tenant_id,
            Reservation.org_id == spec.org_id,
            Reservation.billing_kind == "member",
            Reservation.state == "dispatching",
            Reservation.provider == route.provider,
            Reservation.quote_kind == "fixed",
        )
        .with_for_update(of=Reservation)
    )
    if spec.team_reservation_id:
        query = query.where(Reservation.reservation_id == spec.team_reservation_id)
    if incoming:
        from app.team.parking import rate_version

        fence = incoming.fence
        if spec.run_id != fence.run_id:
            raise BudgetExceeded("team")
        query = query.join(Delivery, Delivery.reservation_id == Reservation.reservation_id).where(
            private_scope_predicate(Delivery, fence.tenant),
            Delivery.effect_id == Reservation.effect_id,
            Delivery.active.is_(True),
            Delivery.state == "dispatched",
            Delivery.run_id == spec.run_id,
            Delivery.generation == fence.generation,
            Delivery.message_id.in_(incoming.messages),
        )
        model = await db.get(Model, route.model_id) if route.model_id else None
        if (
            not model
            or model.tenant_id not in (None, spec.tenant_id)
            or model.provider != route.provider
            or model.model_name != route.model_name
            or model.cost_per_input_token != route.input_price
            or model.cost_per_output_token != route.output_price
        ):
            raise BudgetExceeded("team")
        query = query.where(Reservation.rate_version == rate_version(model))
    else:
        query = query.where(Participant.actor_agent_id == spec.agent_id)
    hold = (await db.scalars(query)).one_or_none()
    if not hold:
        raise BudgetExceeded("team")
    pending = await db.execute(
        select(Attempt.effect_id, Attempt.ended_at, Attempt.lost_amount)
        .join(Effect, Effect.effect_id == Attempt.effect_id)
        .where(
            Effect.tenant_id == hold.tenant_id,
            Effect.org_id == hold.org_id,
            Effect.effect_kind == "model",
            Effect.item_key == f"team/{hold.reservation_id}",
            Effect.state == "dispatching",
        )
    )
    for effect_id, ended_at, estimate in pending:
        if effect_id != call.effect_id or ended_at is None:
            raise BudgetExceeded("team")
        if estimate:
            maximum += estimate
    available = await db.scalar(
        select(func.min(Allocation.allocated - Allocation.drawn - Allocation.released)).where(
            Allocation.reservation_id == hold.reservation_id
        )
    )
    if available is None or maximum > available:
        raise BudgetExceeded("team")
    return hold.reservation_id
