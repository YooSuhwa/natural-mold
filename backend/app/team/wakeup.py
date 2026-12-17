"""Queue one private continuation for a parked independent job."""

from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import prepare_delivery_key
from app.conversation_runs.automatic import automatic_limit_reached
from app.conversation_runs.commands import store_command
from app.conversation_runs.jobs import enqueue_stored_run
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Participant, Reservation
from app.models.team import Delivery, Message, Task, Team
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.execution_contract.identity import digest
from app.team.access import Bound, deny, lock_team, owner, resolve, stored_pins
from app.team.delivery import inspect_pending, reserve_input
from app.team.messages import TeamSession, blockers, question
from app.team.parking import RESUME, WAIT, checkpoint, permitted_parent, price


async def queue_reply(db: AsyncSession, ctx: OrgContext, mid: UUID) -> UUID | None:
    row = await db.scalar(select(Message).filter_by(**owner(ctx), id=mid))
    if row and row.kind == "question" and row.state in ("start", "hold"):
        from app.team.activation import activate

        await prepare_delivery_key(db, ctx)
        return await activate(db, ctx, row)
    if not row or not row.question_id or row.state not in ("resume", "hold"):
        return None
    await prepare_delivery_key(db, ctx)
    team = await lock_team(db, ctx, row.team_id)
    await db.refresh(row)
    task = await db.get_one(Task, row.recipient_id, populate_existing=True)
    if (
        row.state not in ("resume", "hold")
        or task.mode != "independent"
        or task.state != "waiting"
        or not task.waiting_for
        or task.waiting_for != row.question_id
        or not task.interrupt
    ):
        return None
    pins = await stored_pins(db, ctx, team, task.id)
    target = await resolve(db, team, task.id, pins, "send")
    run = target.run
    wait = (run.metadata_json or {}).get(WAIT)
    if run.status != "interrupted" or not isinstance(wait, dict) or (await blockers(db, target))[0]:
        return None
    q = await question(db, team, task.waiting_for)
    cp, iid = await checkpoint(db, ctx, run, q.id)
    if (
        not run.agent_id
        or q.source_run_id != run.id
        or q.source_generation != run.owner_generation
        or wait.get("task") != str(task.id)
        or wait.get("question") != str(q.id)
        or wait.get("checkpoint") != cp
        or cp != task.checkpoint
        or iid != task.interrupt
        or iid != run.interrupt_id
    ):
        raise deny()
    sender = await stored_pins(db, ctx, team, row.sender_id)
    _, _, _, plan, body = await inspect_pending(db, team, target, mid, {row.sender_id: sender})
    quote = await price(db, team, run)
    # Admission takes the company rate slot. Only the collaboration streak is checked here.
    if team.automatic >= 10 or await automatic_limit_reached(
        db, team.conversation_id, ctx, team_price=quote.maximum
    ):
        return None
    binding: dict[str, JsonValue] = {
        "message": str(mid),
        "checkpoint": cp,
        "task": str(task.id),
        "question": str(q.id),
        "version": str(q.version),
        "plan": plan,
        "interrupt": iid,
    }
    token = permitted_parent.set(run.id)
    try:
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=run.conversation_id,
                root_agent_id=run.agent_id,
                context=ctx,
                source="chat",
                run_source="resume",
                input_preview=None,
                parent_run_id=run.id,
                interrupt_id=iid,
                run_metadata={"team_worker_version": 4, RESUME: binding},
                store_private_command=True,
            ),
        )
    finally:
        permitted_parent.reset(token)
    resumed = await db.get_one(ConversationRun, accepted.run_id)
    if resumed.execution_contract_version != 1:
        raise deny()
    await store_command(db, ctx, resumed, payload={RESUME: binding}, checkpoint_id=cp)
    await enqueue_stored_run(db, ctx, resumed.id)
    await reserve_input(db, team, target, row, plan, body, quote, resumed.id, 0)
    actor = await db.scalar(
        select(Participant).filter_by(
            run_id=resumed.id,
            request_id=target.participant.request_id,
            path_id=target.participant.path_id,
            parent_path_id=None,
        )
    )
    if not actor:
        raise deny()
    task.participant_id = actor.participant_id
    await db.flush()
    return resumed.id


async def prepare_reply(
    db: AsyncSession,
    ctx: OrgContext,
    run_id: UUID,
    parent: ConversationRun,
    cp: str | None,
    payload: dict,
) -> dict[str, dict[str, str]]:
    run = await db.get_one(ConversationRun, run_id)
    binding = (run.metadata_json or {}).get(RESUME)
    if (
        not isinstance(binding, dict)
        or payload != {RESUME: binding}
        or not cp
        or run.parent_run_id != parent.id
        or run.conversation_id != parent.conversation_id
        or run.cancel_requested_at
        or run.status not in ("queued", "running")
        or run.execution_contract_version != 1
        or not run.interrupt_id
        or run.interrupt_id != parent.interrupt_id
        or WAIT not in (parent.metadata_json or {})
    ):
        raise deny()
    receipt = await db.scalar(
        select(Delivery).filter_by(**owner(ctx), run_id=run_id, state="reserved", active=True)
    )
    if not receipt or receipt.generation != 0:
        raise deny()
    task = await db.get_one(Task, receipt.task_id)
    if (
        not task.waiting_for
        or cp != task.checkpoint
        or cp != binding.get("checkpoint")
        or binding.get("message") != str(receipt.message_id)
        or task.interrupt != run.interrupt_id
        or (cp, run.interrupt_id) != await checkpoint(db, ctx, parent, task.waiting_for)
    ):
        raise deny()
    return {run.interrupt_id: {RESUME: digest(binding)}}


async def dispatch_reply(
    db: AsyncSession, s: TeamSession, team: Team, target: Bound, q: Message
) -> dict[UUID, str]:
    from langgraph.types import interrupt

    from app.services.execution_contract.effects import claim_effect
    from app.team.continuation import waiting
    from app.team.delivery import pending

    task = target.task
    run = target.run
    receipt = await db.scalar(
        select(Delivery)
        .filter_by(team_id=team.id, task_id=task.id, run_id=run.id, state="reserved", active=True)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not receipt
        or receipt.generation != 0
        or run.parent_run_id != q.source_run_id
        or receipt.interrupt != task.interrupt
    ):
        raise deny()
    _, _, row, plan, body = await pending(db, s, receipt.message_id)
    binding = (run.metadata_json or {}).get(RESUME)
    if (
        row.question_id != q.id
        or row.state != "reserved"
        or run.interrupt_id != task.interrupt
        or binding
        != {
            "message": str(row.id),
            "checkpoint": task.checkpoint,
            "task": str(task.id),
            "question": str(q.id),
            "version": str(q.version),
            "plan": plan,
            "interrupt": task.interrupt,
        }
    ):
        raise deny()
    quote = await price(db, team, run)
    hold = await db.get_one(Reservation, receipt.reservation_id, populate_existing=True)
    if (
        await automatic_limit_reached(
            db, team.conversation_id, s.fence.tenant, team_price=quote.maximum, exclude=run.id
        )
        or hold.effect_id != receipt.effect_id
        or hold.rate_version != quote.rate_version
        or hold.max_amount != quote.maximum
        or interrupt(waiting(q.id)) != {RESUME: digest(binding)}
    ):
        raise deny()
    claim = await claim_effect(db, receipt.effect_id, s.fence, plan, pins=target.pins, paid=True)
    if not claim.send:
        raise deny()
    receipt.generation = s.fence.generation
    receipt.state = "dispatched"
    row.state = "inflight"
    row.consuming_run_id = run.id
    row.consuming_generation = s.fence.generation
    await db.commit()
    return {row.id: body}


async def try_queue(db: AsyncSession, ctx: OrgContext, mid: UUID) -> bool:
    """Own a fresh transaction. A committed reply survives queue contention or worker exit."""
    import logging

    try:
        queued = await queue_reply(db, ctx, mid)
        await db.commit()
        return queued is not None
    except Exception as exc:
        await db.rollback()
        logging.getLogger(__name__).warning("Team resume deferred (%s)", type(exc).__name__)
        return False
