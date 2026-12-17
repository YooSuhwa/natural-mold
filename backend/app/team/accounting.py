"""Reconcile a team input against its existing measured model event, never the run total."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.hooks.base import ModelCharge
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Attempt, Effect, Participant, Reservation
from app.models.model import Model
from app.models.team import Delivery, Message, Task
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.team.parking import rate_version


async def settle_reply(
    db: AsyncSession, run: ConversationRun, calls: tuple[ModelCharge, ...]
) -> None:
    measured = aliased(Attempt)
    rows = await db.execute(
        select(
            Attempt.attempt_id,
            Message.model_event_id,
            Task.mode,
            Task.delegation_id,
            Participant.actor_agent_id,
            Effect.item_key,
            Reservation.rate_version,
        )
        .select_from(Attempt)
        .join(Participant, Participant.participant_id == Attempt.participant_id)
        .join(Delivery, Delivery.effect_id == Attempt.effect_id)
        .join(Task, Task.id == Delivery.task_id)
        .join(Reservation, Reservation.reservation_id == Delivery.reservation_id)
        .join(Message, Message.id == Delivery.message_id)
        .join(measured, measured.spend_event_id == Message.model_event_id)
        .join(Effect, Effect.effect_id == measured.effect_id)
        .where(
            Delivery.tenant_id == run.tenant_id,
            Delivery.org_id == run.org_id,
            Delivery.user_id == run.user_id,
            Delivery.run_id == run.id,
            Delivery.generation == run.owner_generation,
            Delivery.state == "consumed",
            Delivery.active.is_(False),
            Message.team_id == Delivery.team_id,
            Message.recipient_id == Delivery.task_id,
            Message.consuming_run_id == run.id,
            Message.consuming_generation == run.owner_generation,
            Message.state == "consumed",
            Message.read_at.is_not(None),
            Message.consuming_checkpoint.is_not(None),
            Message.model_output_id.is_not(None),
            Attempt.run_id == run.id,
            Attempt.owner_generation == run.owner_generation,
            measured.run_id == run.id,
            measured.owner_generation == run.owner_generation,
            measured.participant_id == Attempt.participant_id,
            measured.outcome == "completed",
            Effect.effect_kind == "model",
            Task.team_id == Delivery.team_id,
            Reservation.effect_id == Delivery.effect_id,
            Participant.run_id == run.id,
            Participant.tenant_id == run.tenant_id,
            Participant.org_id == run.org_id,
        )
    )
    for attempt, event, mode, delegation, actor, item, version in rows:
        matches = [call for call in calls if call.event_id == event]
        if len(matches) != 1:
            continue
        call = matches[0]
        if (
            not actor
            or actor != (call.actor_agent_id or run.agent_id)
            or call.delegation_id != (delegation if mode in ("delegated", "dynamic") else None)
            or item != str(call.delegation_id or "single")
            or call.cost_usd is None
            or not call.usage_date
            or not call.model_id
        ):
            continue
        model = await db.get(Model, call.model_id, populate_existing=True)
        if (
            not model
            or model.tenant_id not in (None, run.tenant_id)
            or rate_version(model) != version
        ):
            continue
        try:
            await reconcile(db, attempt, Evidence("charged", str(event)), (Line.measured(call),))
        except ContractError:
            # Preserve the original usage and the unknown hold for manual reconciliation.
            continue
