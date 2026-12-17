"""Reconcile a resume against its existing measured model event, never the run total."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.hooks.base import ModelCharge
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Attempt, Effect
from app.models.team import Delivery, Message
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, Line, reconcile


async def settle_reply(
    db: AsyncSession, run: ConversationRun, calls: tuple[ModelCharge, ...]
) -> None:
    measured = aliased(Attempt)
    rows = await db.execute(
        select(Attempt.attempt_id, Message.model_event_id)
        .join(Delivery, Delivery.effect_id == Attempt.effect_id)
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
            Effect.item_key == "single",
        )
    )
    for attempt, event in rows:
        matches = [call for call in calls if call.event_id == event]
        if len(matches) != 1:
            continue
        call = matches[0]
        if (
            call.delegation_id
            or call.actor_agent_id not in (None, run.agent_id)
            or call.cost_usd is None
            or not call.usage_date
            or not call.model_id
        ):
            continue
        try:
            await reconcile(db, attempt, Evidence("charged", str(event)), (Line.measured(call),))
        except ContractError:
            # Preserve the original usage and the unknown hold for manual reconciliation.
            continue
