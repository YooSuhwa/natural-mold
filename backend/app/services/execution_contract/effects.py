"""One committed intent per logical slot. A lost response is never a retry token."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, check_access
from app.chat_recovery.fence import RunFence, lock_run_fence
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked, reserve_locked
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.execution_contract import Attempt, Effect, Participant, Reservation
from app.services.execution_contract.identity import ContractError, Scope, digest


@dataclass(frozen=True, slots=True)
class Intent:
    call_id: str
    slot: str
    kind: str
    arguments: str
    plan: str
    idempotency: Literal["read", "key", "none"]
    item: str = "single"


@dataclass(frozen=True, slots=True)
class Claim:
    attempt_id: UUID
    send: bool
    provider_ref: str | None
    result: dict[str, Any] | None = None


async def plan_effect(db: AsyncSession, actor: Participant, intent: Intent) -> Effect:
    Scope(actor.tenant_id, actor.org_id).require_effect(intent.kind)
    if not actor.org_id and (
        actor.run_source != "search_probe" or not actor.job_id or actor.billing_scope != "company"
    ):
        raise ContractError("unsupported")
    if not intent.slot or not intent.item or not intent.kind:
        raise ContractError("unsupported")
    identity = {
        "request_id": actor.request_id,
        "path_id": actor.path_id,
        "slot_key": intent.slot,
        "effect_kind": intent.kind,
        "item_key": intent.item,
        **Scope(actor.tenant_id, actor.org_id).columns(),
    }
    row = await db.scalar(
        select(Effect)
        .filter_by(**identity)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row:
        if (row.args_digest, row.plan_digest, row.idempotency_class, row.call_id) != (
            intent.arguments,
            intent.plan,
            intent.idempotency,
            intent.call_id,
        ):
            raise ContractError("stale")
        return row
    row = Effect(
        **identity,
        call_id=intent.call_id,
        args_digest=intent.arguments,
        plan_digest=intent.plan,
        idempotency_class=intent.idempotency,
    )
    db.add(row)
    await db.flush()
    return row


async def _actor(db: AsyncSession, fence: RunFence, child: UUID | None) -> Participant:
    q = select(Participant).where(
        Participant.run_id == fence.run_id,
        Participant.tenant_id == fence.tenant.tenant_id,
        Participant.org_id == fence.tenant.org_id,
        Participant.caller_user_id == fence.tenant.user_id,
    )
    from app.agent_runtime.delegated_child_control import current_child_actor

    current = current_child_actor()
    if child:
        task = await db.get(ConversationChildTask, child)
        if not task or task.current_run_id != fence.run_id:
            raise ContractError("scope_mismatch")
        q = q.where(Participant.actor_agent_id == task.child_agent_id)
    elif current:
        q = q.where(Participant.actor_agent_id == current.child_agent_id)
    else:
        q = q.where(Participant.parent_path_id.is_(None))
    actor = (await db.scalars(q)).one_or_none()
    if not actor:
        raise ContractError("scope_mismatch")
    return actor


async def _last_attempt(db: AsyncSession, row: Effect) -> Attempt | None:
    return await db.scalar(
        select(Attempt)
        .where(Attempt.effect_id == row.effect_id)
        .order_by(Attempt.attempt_no.desc())
        .limit(1)
    )


async def _paused_delegation(
    db: AsyncSession, row: Effect, fence: RunFence | None, call: ToolDispatch | None
) -> Attempt | None:
    """The ``task`` call a run left open to ask a person, in the run that brings the answer.

    Only that call may go on: the child restarts from its own checkpoint, and every tool it
    uses has a receipt of its own. A run whose worker was lost never ends as ``interrupted``.
    """
    if not (
        fence
        and fence.chat_resume
        and fence.resume_parent
        and call
        and call.opens_delegation
        and row.state == "unknown"
    ):
        return None
    last = await _last_attempt(db, row)
    paused = await db.get(ConversationRun, fence.resume_parent)
    if (
        last
        and paused
        and paused.status == "interrupted"
        and (last.run_id, last.storage_id, last.owner_generation)
        == (paused.id, call.storage_id, paused.owner_generation)
    ):
        return last
    return None


async def _as_paused(
    db: AsyncSession, actor: Participant, fence: RunFence, call: ToolDispatch, intent: Intent
) -> Intent:
    """The answered ``task`` call keeps the plan it paused with.

    The plan holds the versions of the tools' settings, which may change while the child's
    card waits. The call itself sends nothing: each tool the child uses is planned and checked
    with the settings of now. Its arguments still have to be the ones it paused with.
    """
    if not call.opens_delegation:
        return intent
    row = await db.scalar(
        select(Effect)
        .where(
            Effect.request_id == actor.request_id,
            Effect.path_id == actor.path_id,
            Effect.slot_key == intent.slot,
            Effect.effect_kind == intent.kind,
            Effect.item_key == intent.item,
        )
        .with_for_update()
    )
    if row is None or await _paused_delegation(db, row, fence, call) is None:
        return intent
    return replace(intent, plan=row.plan_digest)


async def _prior(db: AsyncSession, row: Effect, call: ToolDispatch | None) -> Claim:
    last = await _last_attempt(db, row)
    if not last:
        raise ContractError("missing_receipt")
    result = None
    if call:
        receipt = await db.get(ConversationRunToolReceipt, (last.run_id, last.storage_id))
        if (
            not receipt
            or receipt.tool_name != call.tool_name
            or receipt.effect_kind != call.effect_kind
            or receipt.owner_generation != last.owner_generation
            or receipt.status != row.state
            or (not call.read_only and row.state != "auth_rejected")
            or not isinstance(receipt.result_json, dict)
        ):
            raise ContractError("recovery_effect_unconfirmed")
        result = receipt.result_json
    return Claim(last.attempt_id, False, row.provider_ref, result)


async def claim_effect(
    db: AsyncSession,
    effect_id: UUID,
    fence: RunFence,
    plan_digest: str,
    *,
    pins: Pins,
    call: ToolDispatch | None = None,
    paid: bool = False,
) -> Claim:
    actor = await _authorize_claim(db, fence, pins, call)
    return await _claim_locked(db, actor, effect_id, fence, plan_digest, pins, call, paid)


async def _authorize_claim(
    db: AsyncSession, fence: RunFence, pins: Pins | None, call: ToolDispatch | None
) -> Participant:
    from app.authz.execution_mode import available

    if fence.contract_version != 1 or not available(fence.tenant.tenant_id, fence.tenant.org_id):
        raise ContractError("unsupported")
    actor = await _actor(db, fence, call.child_id if call else None)
    bound = fence.pins_for(actor.actor_agent_id if actor.parent_path_id else None)
    if pins is None:
        pins = Pins(fence.tenant, bound)
    if not set(bound).issubset(pins.credentials) or pins.context != fence.tenant:
        raise ContractError("denied")
    decision = await check_access(db, actor.participant_id, "send", pins)
    if decision.code == "held":
        from app.chat_recovery.fence import ExecutionAuthorityUnavailable

        raise ExecutionAuthorityUnavailable("Execution authority temporarily unavailable")
    if not decision.allowed:
        raise ContractError("denied")
    if fence.main_access and not (call and call.main_read):
        from app.services.moldy_access_run import require_main_action

        run = await db.get(ConversationRun, fence.run_id)
        if not run:
            raise ContractError("denied")
        await require_main_action(db, fence.tenant, "tool", run=run)
    await lock_run_fence(db, fence)
    return actor


@dataclass(frozen=True)
class ProbePins:
    plan_digest: str
    approved_digest: None = None
    approval_until: None = None


async def _claim_locked(
    db: AsyncSession,
    actor: Participant,
    effect_id: UUID,
    fence: RunFence | None,
    plan_digest: str,
    pins: Pins | ProbePins,
    call: ToolDispatch | None,
    paid: bool,
) -> Claim:
    if isinstance(pins, ProbePins) and (
        actor.org_id or actor.run_source != "search_probe" or fence is not None
    ):
        raise ContractError("unsupported")
    if fence is None and (not actor.job_id or actor.run_id or call or not paid):
        raise ContractError("unsupported")
    row = await db.scalar(
        select(Effect)
        .where(
            Effect.effect_id == effect_id,
            Effect.request_id == actor.request_id,
            Effect.path_id == actor.path_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not row
        or row.plan_digest != plan_digest
        or (pins.plan_digest is not None and pins.plan_digest != row.plan_digest)
        or (
            call
            and (
                row.args_digest != (call.logical_digest or call.arguments_sha256)
                or row.call_id != call.call_id
            )
        )
    ):
        raise ContractError("stale")
    paused = await _paused_delegation(db, row, fence, call)
    if row.state != "planned" and not paused:
        return await _prior(db, row, call)
    hold = await db.scalar(
        select(Reservation)
        .where(Reservation.effect_id == effect_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        row.idempotency_class == "none"
        and row.effect_kind == "destructive"
        and (pins.approved_digest != row.plan_digest or not pins.approval_until)
    ):
        raise ContractError("approval_required")
    if (paid or row.effect_kind == "paid") and not hold:
        raise ContractError("unreserved")
    if call and fence and await db.get(ConversationRunToolReceipt, (fence.run_id, call.storage_id)):
        raise ContractError("missing_effect")
    if hold:
        if hold.state != "reserved":
            raise ContractError("unreserved")
        from .budget import before_send

        await before_send(db, row, hold)
    if call and fence:
        await reserve_locked(db, fence, call)
        await db.flush()
    if row.idempotency_class == "key":
        row.provider_ref = digest(
            [str(actor.run_id or actor.job_id), row.call_id, row.item_key, str(row.effect_id)]
        )
    attempt = Attempt(
        **Scope(actor.tenant_id, actor.org_id).columns(),
        effect_id=effect_id,
        participant_id=actor.participant_id,
        request_id=actor.request_id,
        path_id=actor.path_id,
        attempt_no=paused.attempt_no + 1 if paused else 1,
        owner_generation=fence.generation if fence else 1,
        run_id=actor.run_id,
        storage_id=call.storage_id if call else None,
    )
    db.add(attempt)
    row.state = "dispatching"
    await db.flush()
    return Claim(attempt.attempt_id, True, row.provider_ref)


async def _reject_ambiguous_receipt(
    db: AsyncSession, actor: Participant, fence: RunFence, call: ToolDispatch, intent: Intent
) -> None:
    """S0 keyed a child by physical task or 'single'. Never replay an uncertain send."""
    previous = await db.scalar(
        select(Effect.effect_id).where(
            Effect.request_id == actor.request_id,
            Effect.path_id == actor.path_id,
            Effect.slot_key == intent.slot,
            Effect.effect_kind == "tool",
            Effect.item_key.in_(("single", str(call.child_id))),
        )
    )
    if previous:
        raise ContractError("stale")
    for old_id in {call.call_id, replace(call, delegation_id=None).storage_id}:
        if not await db.get(ConversationRunToolReceipt, (fence.run_id, old_id)):
            continue
        owners = set(
            await db.scalars(
                select(Attempt.path_id).filter_by(
                    request_id=actor.request_id, run_id=fence.run_id, storage_id=old_id
                )
            )
        )
        if not owners or actor.path_id in owners:
            raise ContractError("stale")


async def dispatch_tool(
    db: AsyncSession, fence: RunFence, call: ToolDispatch
) -> dict[str, Any] | None:
    try:
        from app.agent_runtime.delegated_child_control import current_delegation_id
        from app.skills.execution.skill_dispatch import guarded

        if guarded(fence, call):
            raise ContractError("skill_plan_missing")
        if call.delegation_id != current_delegation_id():
            raise ContractError("scope_mismatch")
        actor = await _authorize_claim(db, fence, None, call)
        pins = Pins(
            fence.tenant, fence.pins_for(actor.actor_agent_id if actor.parent_path_id else None)
        )
        from app.authz.execution_pins import ResourcePin, definition_pins
        from app.authz.tool_definitions import DefinitionPin

        versions = sorted(
            (p.kind, str(p.resource_id), p.version, str(p.required), "direct")
            if isinstance(p, DefinitionPin)
            else (p.kind, str(p.resource_id), str(p.credential_id), p.revision, p.mode)
            for p in [
                *definition_pins(pins.credentials),
                *(item for item in pins.credentials if isinstance(item, ResourcePin)),
            ]
        )
        plan: list[object] = [call.tool_name, call.effect_kind, actor.policy_version]
        if versions:
            plan.append(versions)
        intent = Intent(
            call.call_id,
            call.slot or call.storage_id,
            "tool",
            call.logical_digest or call.arguments_sha256,
            digest(plan),
            "read" if call.read_only else "none",
            str(call.invocation_id or "single"),
        )
        if call.delegation_id:
            await _reject_ambiguous_receipt(db, actor, fence, call, intent)
        intent = await _as_paused(db, actor, fence, call, intent)
        row = await plan_effect(db, actor, intent)
        claim = await _claim_locked(db, actor, row.effect_id, fence, intent.plan, pins, call, False)
        await db.commit()
        return claim.result
    except ContractError as exc:
        raise ToolRecoveryBlocked("recovery_effect_unconfirmed") from exc


async def complete_tool(db: AsyncSession, fence: RunFence, call: ToolDispatch, status: str) -> None:
    pair = (
        await db.execute(
            select(Attempt, Effect)
            .join(Effect, Effect.effect_id == Attempt.effect_id)
            .where(
                Attempt.run_id == fence.run_id,
                Attempt.storage_id == call.storage_id,
                Attempt.owner_generation == fence.generation,
                Attempt.ended_at.is_(None),
                Effect.state == "dispatching",
                Effect.args_digest == (call.logical_digest or call.arguments_sha256),
            )
            .with_for_update()
        )
    ).one_or_none()
    if not pair:
        raise ToolRecoveryBlocked("tool_receipt_conflict")
    attempt, row = pair
    attempt.outcome = row.state = status
    attempt.ended_at = datetime.now(UTC)
    row.result_ref = str(attempt.attempt_id)


async def mark_uncertain(db: AsyncSession, run_id: UUID, generation: int) -> None:
    """Under the retiring owner's locked run, before releasing or rotating the fence."""
    await _mark_uncertain(db, Attempt.run_id == run_id, Attempt.owner_generation == generation)


async def retire_evaluation(db: AsyncSession, request_id: UUID, job_id: UUID) -> None:
    actors = select(Participant.participant_id).filter_by(request_id=request_id, job_id=job_id)
    await _mark_uncertain(
        db,
        Attempt.request_id == request_id,
        Attempt.run_id.is_(None),
        Attempt.participant_id.in_(actors),
    )


async def _mark_uncertain(db: AsyncSession, *scope: Any) -> None:
    pairs = await db.execute(
        select(Attempt, Effect)
        .join(Effect, Effect.effect_id == Attempt.effect_id)
        .where(
            *scope,
            Attempt.ended_at.is_(None),
            Effect.state == "dispatching",
        )
        .with_for_update()
    )
    for attempt, row in pairs:
        row.state = attempt.outcome = "unknown"
        attempt.ended_at = datetime.now(UTC)
        hold = await db.scalar(
            select(Reservation).where(Reservation.effect_id == row.effect_id).with_for_update()
        )
        if hold and hold.state == "dispatching":
            if row.effect_kind == "paid":
                from app.services.skill_plan_lifecycle import release_unstarted_image

                if await release_unstarted_image(db, row, hold):
                    row.state = attempt.outcome = "canceled"
                    continue
            hold.state = "unknown"
