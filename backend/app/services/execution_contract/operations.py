"""Internal v1 operator queries. No automatic expiry for a dispatched effect."""

from collections import Counter
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.execution_contract import (
    Attempt,
    ChargeLink,
    Continuation,
    Effect,
    ExecutionRequest,
    Participant,
    Reservation,
)
from app.models.spend_event import SpendEvent

from .budget import release
from .identity import ContractError, Scope

LIVE = ("accepted", "running", "waiting")


async def _pending_model_events(db: AsyncSession, effects: Select[tuple[UUID]]) -> list[UUID]:
    return list(
        await db.scalars(
            select(Attempt.attempt_id)
            .join(
                SpendEvent,
                (Attempt.spend_event_id == SpendEvent.event_id)
                & (Attempt.tenant_id == SpendEvent.tenant_id),
            )
            .where(
                Attempt.effect_id.in_(effects),
                SpendEvent.settled_at.is_(None) | Attempt.outcome.in_(("conflict", "unpriced")),
            )
        )
    )


async def inventory(db: AsyncSession, scope: Scope, *, version: int = 1) -> dict[str, int]:
    """Return counts only, never payloads or identifiers. One version and scope per call."""
    req = select(ExecutionRequest.request_id).filter_by(**scope.columns(), contract_version=version)
    effects = select(Effect.effect_id).where(Effect.request_id.in_(req))
    totals: Counter[str] = Counter()
    for label, query in (
        ("request", select(ExecutionRequest.state).where(ExecutionRequest.request_id.in_(req))),
        (
            "wait",
            select(Continuation.wait_kind).where(
                Continuation.request_id.in_(req.where(ExecutionRequest.state == "waiting")),
                Continuation.consumed_at.is_(None),
            ),
        ),
        ("effect", select(Effect.state).where(Effect.effect_id.in_(effects))),
        ("reservation", select(Reservation.state).where(Reservation.effect_id.in_(effects))),
    ):
        for state in await db.scalars(query):
            totals[f"{label}.{state}"] += 1
    for direction, pending in await db.execute(
        select(ChargeLink.direction, SpendEvent.event_id)
        .outerjoin(
            SpendEvent,
            (ChargeLink.spend_event_id == SpendEvent.event_id)
            & (ChargeLink.tenant_id == SpendEvent.tenant_id)
            & SpendEvent.settled_at.is_(None),
        )
        .where(ChargeLink.effect_id.in_(effects))
    ):
        totals["refunds"] += int(direction < 0)
        totals["unposted"] += int(pending is not None)
    if pending_models := await _pending_model_events(db, effects):
        totals["unposted"] += len(pending_models)
    for files in await db.scalars(
        select(ConversationRunInput.attachment_ids).where(
            ConversationRunInput.execution_request_id.in_(req)
        )
    ):
        totals["files"] += len(files or [])
    return dict(totals)


async def cancel_plans(db: AsyncSession, request_id: UUID) -> None:
    """Under a terminal request lock. A dispatching or lost operation keeps its hold."""
    for row in await db.scalars(
        select(Effect)
        .where(Effect.request_id == request_id, Effect.state == "planned")
        .order_by(Effect.effect_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ):
        hold = await db.scalar(
            select(Reservation).where(Reservation.effect_id == row.effect_id).with_for_update()
        )
        if hold:
            if hold.state not in ("reserved", "released"):
                continue
            await release(db, hold)
        row.state = "canceled"
    from app.services.skill_plan_lifecycle import cancel_pending

    await cancel_pending(db, request_id)
    await db.flush()


async def retire_references(
    db: AsyncSession,
    scope: Scope,
    request_id: UUID,
    *,
    retain_until: datetime,
    owner_delete: bool = False,
) -> None:
    """Detach live payload FKs after retention. Preserve original keys and charge evidence."""
    now = datetime.now(UTC)
    if utc(retain_until) > now:
        raise ContractError("retained")
    inputs = (
        await db.scalars(
            select(ConversationRunInput)
            .where(ConversationRunInput.execution_request_id == request_id)
            .order_by(ConversationRunInput.id)
            .with_for_update()
        )
    ).all()
    req = await db.scalar(
        select(ExecutionRequest)
        .filter_by(**scope.columns(), request_id=request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not req or req.state in LIVE or (not owner_delete and utc(req.deadline) > now):
        raise ContractError("retained")
    for row in await db.scalars(
        select(Effect)
        .where(Effect.request_id == request_id)
        .order_by(Effect.effect_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ):
        if row.state not in ("completed", "auth_rejected", "canceled"):
            raise ContractError("unconfirmed")
        hold = await db.scalar(
            select(Reservation)
            .where(Reservation.effect_id == row.effect_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if hold and hold.state not in ("settled", "released"):
            raise ContractError("unconfirmed")
        if await db.scalar(
            select(ChargeLink.charge_id)
            .join(
                SpendEvent,
                (SpendEvent.event_id == ChargeLink.spend_event_id)
                & (SpendEvent.tenant_id == ChargeLink.tenant_id),
            )
            .where(ChargeLink.effect_id == row.effect_id, SpendEvent.settled_at.is_(None))
            .limit(1)
        ):
            raise ContractError("unconfirmed")
    attempts = (
        await db.scalars(select(Attempt).where(Attempt.request_id == request_id).with_for_update())
    ).all()
    if any(not a.ended_at for a in attempts) or await _pending_model_events(
        db, select(Effect.effect_id).where(Effect.request_id == request_id)
    ):
        raise ContractError("unconfirmed")
    from app.services.skill_plan_lifecycle import detach

    await detach(db, request_id)
    for a in attempts:
        a.run_id = a.storage_id = None
    for c in await db.scalars(select(Continuation).where(Continuation.request_id == request_id)):
        c.target_run_id = c.resumed_run_id = None
    for actor in await db.scalars(select(Participant).where(Participant.request_id == request_id)):
        if actor.run_id:
            actor.retired_run_id, actor.run_id = actor.run_id, None
    for item in inputs:
        item.execution_request_id = None
    from sqlalchemy import delete

    from app.models.team import Team

    await db.execute(delete(Team).where(Team.request_id == request_id))
    req.input_id = req.root_run_id = req.conversation_id = None
    await db.flush()


async def detach_conversation(
    db: AsyncSession, conversation: Conversation, *, owner_delete: bool = False
) -> bool:
    """Under a locked conversation, detach all eligible references or leave all intact."""
    from app.authz.execution_mode import bind_org

    if not conversation.tenant_id or not conversation.org_id:
        return True
    await bind_org(db, conversation.tenant_id, conversation.org_id)
    scope = Scope(conversation.tenant_id, conversation.org_id)
    refs = await db.scalars(
        select(ExecutionRequest.request_id)
        .filter_by(**scope.columns(), conversation_id=conversation.id)
        .order_by(ExecutionRequest.request_id)
    )
    try:
        async with db.begin_nested():
            for ref in refs:
                await retire_references(
                    db, scope, ref, retain_until=datetime.now(UTC), owner_delete=owner_delete
                )
    except ContractError:
        return False
    return True
