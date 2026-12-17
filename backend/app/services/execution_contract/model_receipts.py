"""Attach native model callbacks to v1 without creating another reservation or spend."""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_mode import bind_org
from app.hooks.base import ModelCharge
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Attempt, Effect, Participant
from app.models.spend_event import SpendEvent

from .identity import ContractError, Scope, digest


async def link_model_receipts(
    db: AsyncSession, run: ConversationRun, calls: tuple[ModelCharge, ...]
) -> None:
    """Persist after the lease exits, in the transaction staging the original receipts."""
    if not run.org_id or not run.tenant_id or run.owner_generation < 1:
        raise ContractError("scope_mismatch")
    await bind_org(db, run.tenant_id, run.org_id)
    fields = Scope(run.tenant_id, run.org_id).columns()
    actors = {
        actor.actor_agent_id: actor
        for actor in await db.scalars(
            select(Participant)
            .filter_by(**fields, run_id=run.id, caller_user_id=run.user_id)
            .order_by(Participant.participant_id)
            .with_for_update()
        )
    }
    for call in sorted(calls, key=lambda c: c.event_id.bytes):
        actor = actors.get(call.actor_agent_id or run.agent_id)
        if not actor:
            raise ContractError("scope_mismatch")
        receipt = await db.get(
            SpendEvent, (run.tenant_id, call.event_id), with_for_update=True, populate_existing=True
        )
        if not receipt:
            raise ContractError("missing_receipt")
        for name, value in (
            ("user_id", run.user_id),
            ("org_id", run.org_id),
            ("agent_id", run.agent_id),
        ):
            recorded = (
                getattr(receipt, name) if receipt.settled_at else (receipt.payload or {}).get(name)
            )
            if str(recorded) != str(value):
                raise ContractError("scope_mismatch")
        payload = receipt.payload or {}
        amount = receipt.cost_usd if receipt.settled_at else payload.get("cost_usd")
        same = all(
            str(value) == str(getattr(receipt, attr) if receipt.settled_at else payload.get(key))
            for attr, key, value in (
                ("model_id", "model_id", call.model_id),
                ("tokens_in", "tokens_in", call.tokens_in),
                ("tokens_out", "tokens_out", call.tokens_out),
                ("spent_on", "date", call.usage_date or datetime.now(UTC).date()),
            )
        )
        outcome = "completed" if call.cost_usd is not None else "unpriced"
        scale = Decimal("0.00000001")
        if (
            not same
            or amount is None
            or Decimal(str(amount)).quantize(scale)
            != Decimal(str(call.cost_usd or 0)).quantize(scale)
        ):
            outcome = "conflict"
        prior = await db.scalar(
            select(Attempt).filter_by(tenant_id=run.tenant_id, spend_event_id=call.event_id)
        )
        if prior:
            item = await db.scalar(select(Effect.item_key).filter_by(effect_id=prior.effect_id))
            if prior.participant_id != actor.participant_id or item != str(
                call.delegation_id or "single"
            ):
                raise ContractError("conflicting_event")
            if outcome != prior.outcome:
                prior.outcome = "conflict"
                await db.flush()
            continue
        ref = str(call.event_id)
        effect = Effect(
            **fields,
            request_id=actor.request_id,
            path_id=actor.path_id,
            call_id=ref,
            slot_key=ref,
            effect_kind="model",
            item_key=str(call.delegation_id or "single"),
            args_digest=digest([ref, str(call.model_id)]),
            plan_digest=digest([actor.policy_version, str(call.model_id)]),
            idempotency_class="none",
            state="completed",
            result_ref=ref,
        )
        db.add(effect)
        await db.flush()
        db.add(
            Attempt(
                **fields,
                request_id=actor.request_id,
                path_id=actor.path_id,
                effect_id=effect.effect_id,
                participant_id=actor.participant_id,
                attempt_no=1,
                owner_generation=run.owner_generation,
                run_id=run.id,
                spend_event_id=call.event_id,
                ended_at=datetime.now(UTC),
                outcome=outcome,
            )
        )
        await db.flush()
