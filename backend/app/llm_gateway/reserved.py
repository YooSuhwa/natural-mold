"""Send an attempt that a paid evaluation already claimed, and record what came back.

The evaluation reserved the amount and settles it from the provider's receipt. This ledger never
books money: it checks that the send is the approved one, uses its attempt once and notes the
reply on the attempt.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, false, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.database import tenant_session
from app.llm_authz.contract import official
from app.models.execution_contract import Attempt, Effect, Participant, Reservation
from app.models.skill_evaluation import SkillEvaluationRun

from .contracts import CallSpec, Failure, Outcome, ReservedSend, Route, RouteCall, Ticket

_NOTHING_SPENT = Decimal(0)


class ReservedSendChanged(Exception):
    """The approval does not cover this send. Nothing was sent, and the attempt never will be."""

    code = "llm_reserved_send_changed"


class ReservedSendUsed(Exception):
    """This owner has no unused attempt here. An earlier send may have reached the provider."""

    code = "llm_reserved_send_used"


def _owner(spec: CallSpec) -> OrgContext:
    if spec.org_id is None or spec.user_id is None:
        raise ReservedSendUsed(ReservedSendUsed.code)
    return OrgContext(spec.org_id, spec.tenant_id, spec.user_id)


def _approved(reserved: ReservedSend, route: Route) -> ColumnElement[bool]:
    """The quote the person accepted names this slot's model and address."""
    if route.provider != "openai_compatible" and not (
        route.base_url and official(route.provider, route.base_url)
    ):
        return false()
    quote = SkillEvaluationRun.run_config["quote"]
    slot = quote["slot_routes"][reserved.slot.partition("/")[0]]
    gateway = quote["gateway"].as_string()
    agent = and_(
        SkillEvaluationRun.kind == "agent",
        slot["provider"].as_string() == route.provider,
        slot["model_name"].as_string() == route.model_name,
        slot["base_url"].as_string() == route.base_url,
    )
    answer = and_(
        SkillEvaluationRun.kind == "answer",
        quote["provider"].as_string() == route.provider,
        quote["model"].as_string() == route.model_name,
        gateway == route.base_url if route.provider == "openai_compatible" else gateway.is_(None),
    )
    return and_(quote["quote_id"].as_string() == reserved.quote_id, or_(agent, answer))


class ReservedLedger:
    def __init__(self, reserved: ReservedSend) -> None:
        self.reserved = reserved

    @asynccontextmanager
    async def _transaction(self, spec: CallSpec) -> AsyncIterator[AsyncSession]:
        async with tenant_session(_owner(spec)) as db:
            yield db
            await db.commit()

    async def open(self, call: RouteCall) -> Ticket:
        """Check the approval and use the attempt in one statement, so two openers send once.

        A refused attempt is used up as well, because its owner then gives the reservation back.
        """
        reserved, spec, route = self.reserved, call.spec, call.route
        owner = _owner(spec)
        unused = update(Attempt).where(
            Attempt.attempt_id == reserved.attempt_id,
            Attempt.tenant_id == owner.tenant_id,
            Attempt.org_id == owner.org_id,
            Attempt.purpose.is_(None),
            Attempt.ended_at.is_(None),
        )
        approved = (
            select(Effect.effect_id)
            .join(Reservation, Reservation.effect_id == Effect.effect_id)
            .join(SkillEvaluationRun, SkillEvaluationRun.id == reserved.job_id)
            .join(Participant, Participant.job_id == SkillEvaluationRun.id)
            .where(
                Effect.effect_id == Attempt.effect_id,
                Effect.state == "dispatching",
                Effect.slot_key == reserved.slot,
                Effect.plan_digest == reserved.quote_id,
                Reservation.state == "dispatching",
                Participant.participant_id == Attempt.participant_id,
                Participant.caller_user_id == owner.user_id,
                private_skill_child_predicate(SkillEvaluationRun, owner),
                SkillEvaluationRun.status.in_(("running", "grading")),
                SkillEvaluationRun.cancellation_requested_at.is_(None),
                _approved(reserved, route),
            )
            .exists()
        )
        async with self._transaction(spec) as db:
            effect_id = await db.scalar(
                unused.where(approved)
                .values(
                    purpose=spec.purpose,
                    model_id=route.model_id,
                    route_key=route.key,
                    transport=route.transport,
                )
                .returning(Attempt.effect_id)
                .execution_options(synchronize_session=False)
            )
            refused = effect_id is None and await db.scalar(
                unused.values(purpose=spec.purpose)
                .returning(Attempt.attempt_id)
                .execution_options(synchronize_session=False)
            )
        if effect_id is None:
            error = ReservedSendChanged if refused else ReservedSendUsed
            raise error(error.code)
        call.effect_id = effect_id
        return Ticket(reserved.attempt_id, _NOTHING_SPENT)

    async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> Decimal | None:
        values: dict[str, Any] = {
            "first_token_ms": outcome.first_token_ms,
            "latency_ms": outcome.latency_ms,
        }
        if (failure := outcome.failure) is not None:
            values |= {
                "error_kind": failure.kind.value,
                "http_status": failure.status,
                "provider_request_id": failure.request_id,
            }
        if (usage := outcome.usage) is not None:
            values |= {
                "tokens_in": usage.tokens_in,
                "tokens_out": usage.tokens_out,
                "response_model": usage.response_model,
            }
        await self._note(call.spec, values)
        return None

    async def abandon(self, call: RouteCall, failure: Failure) -> Decimal | None:
        if call.effect_id is not None:
            await self._note(call.spec, {"error_kind": failure.kind.value})
        return None

    async def _note(self, spec: CallSpec, values: dict[str, Any]) -> None:
        """The evaluation ends the attempt and settles it, so only the reply is noted here."""
        async with self._transaction(spec) as db:
            await db.execute(
                update(Attempt)
                .where(
                    Attempt.attempt_id == self.reserved.attempt_id,
                    Attempt.tenant_id == spec.tenant_id,
                    Attempt.purpose == spec.purpose,
                )
                .values(values)
                .execution_options(synchronize_session=False)
            )


__all__ = ["ReservedLedger", "ReservedSendChanged", "ReservedSendUsed"]
