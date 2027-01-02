"""One new, paid chat turn for a question addressed to an idle parent."""

from contextvars import ContextVar
from dataclasses import replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.authz.execution_access import Pins, check_access
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.chat_recovery.fence import RunFence
from app.conversation_runs.automatic import automatic_limit_reached
from app.conversation_runs.inbox import StartedInput, admit_inbox_post
from app.conversation_runs.jobs import enqueue_run
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.execution_contract import Participant, Reservation
from app.models.team import Delivery, Message, Task, Team
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_queue_persistence import InputSender
from app.services.execution_contract.effects import claim_effect
from app.team.access import Bound, deny, lock_team, owner, resolve, snapshot, stored_pins
from app.team.delivery import inspect_pending, pending, reserve_input
from app.team.messages import TeamSession
from app.team.parking import price

ACTIVATION = "team_question_start"
SOURCE = "team_message"
NOTICE = "협업 질문이 도착했습니다."
posting: ContextVar[UUID | None] = ContextVar("team_question_post", default=None)


async def activate(db: AsyncSession, ctx: OrgContext, row: Message) -> UUID | None:
    team = await lock_team(db, ctx, row.team_id)
    await db.refresh(row)
    if row.decision != "open" or row.state not in ("start", "hold") or row.read_at:
        return None
    pins = await stored_pins(db, ctx, team, row.recipient_id)
    root = await resolve(db, team, row.recipient_id, pins, "read")
    if (
        root.task.mode != "root"
        or root.task.state != "idle"
        or root.run.status != "completed"
        or not root.run.agent_id
        or await db.scalar(
            select(ConversationRunInput.id)
            .filter_by(conversation_id=team.conversation_id, status="pending")
            .limit(1)
        )
    ):
        return None
    latest = await db.scalar(
        select(ConversationRun)
        .filter_by(conversation_id=team.conversation_id)
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    if (
        not latest
        or latest.status != "completed"
        or (latest.id != root.run.id and not await belongs(db, root.task, latest.id))
    ):
        return None
    sender = await db.get_one(Task, row.sender_id)
    if sender.mode != "independent" or sender.team_id != team.id:
        raise deny()
    proof = await stored_pins(db, ctx, team, sender.id)
    _, _, _, plan, body = await inspect_pending(db, team, root, row.id, {sender.id: proof})
    quote = await price(db, team, root.run)
    if team.automatic >= 10 or await automatic_limit_reached(
        db, team.conversation_id, ctx, team_price=quote.maximum
    ):
        return None
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=team.conversation_id,
            root_agent_id=root.run.agent_id,
            context=ctx,
            source="chat",
            input_preview=None,
            run_metadata={
                "team_worker_version": 4,
                "inbox_source": SOURCE,
                ACTIVATION: str(row.id),
            },
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    actor = await db.scalar(select(Participant).filter_by(run_id=run.id, parent_path_id=None))
    if (
        not actor
        or run.execution_contract_version != 1
        or actor.actor_agent_id != root.run.agent_id
    ):
        raise deny()
    token = posting.set(run.id)
    try:
        posted = await admit_inbox_post(
            db,
            StartedInput(
                run,
                ctx,
                f"team:{row.id}",
                {"messages": [{"role": "user", "content": NOTICE}]},
                [],
                source=SOURCE,
                sender=InputSender(sender.conversation_id, row.source_run_id, sender.delegation_id),
                checkpoint_id=None if team.branch == "default" else team.branch,
            ),
        )
    finally:
        posting.reset(token)
    if not posted.input or not posted.created:
        raise deny()
    await enqueue_run(db, ctx, run_id=run.id, input_id=posted.input.id)
    await reserve_input(
        db, team, replace(root, participant=actor), row, plan, body, quote, run.id, 0
    )
    return run.id


async def belongs(db: AsyncSession, root: Task, run_id: UUID) -> bool:
    return bool(
        await db.scalar(
            select(Delivery.id)
            .filter_by(team_id=root.team_id, task_id=root.id, run_id=run_id)
            .where(Delivery.state.in_(("consumed", "dispatched")))
        )
    )


async def bound_turn(db: AsyncSession, session: TeamSession, target: Bound) -> Bound:
    fence = session.fence
    run = await db.get_one(ConversationRun, fence.run_id, populate_existing=True)
    actor = await db.scalar(select(Participant).filter_by(run_id=run.id, parent_path_id=None))
    if (
        not actor
        or actor.actor_agent_id != target.run.agent_id
        or run.status != "running"
        or run.cancel_requested_at
        or run.conversation_id != target.task.conversation_id
        or run.source != "chat"
        or (run.metadata_json or {}).get(ACTIVATION) != str(session.activation)
        or target.task.mode != "root"
        or target.task.state != "idle"
        or target.run.status != "completed"
        or snapshot(run, target.pins) != target.task.runtime_digest
        or not (
            await check_access(db, actor.participant_id, "send", target.pins, ask_lenders=False)
        ).allowed
        or not await db.scalar(
            select(Delivery.id)
            .filter_by(
                team_id=session.team_id,
                task_id=session.task_id,
                run_id=run.id,
                message_id=session.activation,
            )
            .where(Delivery.state.in_(("reserved", "dispatched", "consumed")))
        )
    ):
        raise deny()
    return replace(target, run=run, participant=actor)


async def open_session(db: AsyncSession, fence: RunFence, run: ConversationRun) -> TeamSession:
    ctx = fence.tenant
    record = await db.scalar(select(Delivery).filter_by(**owner(ctx), run_id=run.id))
    if not record or (run.metadata_json or {}).get(ACTIVATION) != str(record.message_id):
        raise deny()
    team = await db.get_one(Team, record.team_id)
    pins = {record.task_id: Pins(ctx, fence.pins_for(None))}
    for tid in await db.scalars(select(Task.id).filter_by(team_id=team.id, mode="independent")):
        pins[tid] = await stored_pins(db, ctx, team, tid)
    return TeamSession(team.id, record.task_id, fence, pins, activation=record.message_id)


async def dispatch(
    db: AsyncSession, session: TeamSession, team: Team, root: Bound
) -> dict[UUID, str]:
    run = root.run
    receipt = await db.scalar(
        select(Delivery)
        .filter_by(
            team_id=team.id, task_id=root.task.id, message_id=session.activation, run_id=run.id
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not receipt:
        raise deny()
    if receipt.state == "consumed" and receipt.generation == session.fence.generation:
        return {}
    if receipt.state != "reserved" or not receipt.active or receipt.generation:
        raise deny()
    _, _, row, plan, body = await pending(db, session, receipt.message_id)
    quote = await price(db, team, run)
    hold = await db.get_one(Reservation, receipt.reservation_id, populate_existing=True)
    if (
        row.state != "reserved"
        or row.kind != "question"
        or row.decision != "open"
        or hold.effect_id != receipt.effect_id
        or hold.rate_version != quote.rate_version
        or hold.max_amount != quote.maximum
        or await automatic_limit_reached(
            db, team.conversation_id, session.fence.tenant, team_price=quote.maximum, exclude=run.id
        )
    ):
        raise deny()
    claim = await claim_effect(
        db, receipt.effect_id, session.fence, plan, pins=root.pins, paid=True
    )
    if not claim.send:
        raise deny()
    receipt.generation = session.fence.generation
    receipt.state = "dispatched"
    row.state = "inflight"
    row.consuming_run_id = run.id
    row.consuming_generation = session.fence.generation
    await db.commit()
    return {row.id: body}


async def valid_input(db: AsyncSession, ctx: OrgContext, item: ConversationRunInput) -> bool:
    if (
        item.source != SOURCE
        or item.status != "claimed"
        or not item.run_id
        or not item.execution_request_id
        or item.attachment_ids
        or item.input_payload != {"messages": [{"role": "user", "content": NOTICE}]}
    ):
        return False
    run = await db.get_one(ConversationRun, item.run_id, populate_existing=True)
    meta = run.metadata_json or {}
    if (
        run.execution_contract_version != 1
        or run.source != "chat"
        or run.cancel_requested_at
        or run.conversation_id != item.conversation_id
        or meta.get("inbox_source") != SOURCE
        or not meta.get(ACTIVATION)
        or item.client_request_id != f"team:{meta[ACTIVATION]}"
    ):
        return False
    match = await db.scalar(
        select(Message.id)
        .join(Delivery, Delivery.message_id == Message.id)
        .join(Team, Team.id == Delivery.team_id)
        .join(Task, Task.id == Message.sender_id)
        .join(Participant, Participant.run_id == Delivery.run_id)
        .where(
            Team.conversation_id == run.conversation_id,
            private_scope_predicate(Team, ctx),
            Team.closed.is_(False),
            Task.team_id == Team.id,
            Task.delegation_id == item.sender_task_id,
            Task.conversation_id == item.sender_conversation_id,
            Task.mode == "independent",
            Participant.request_id == item.execution_request_id,
            Participant.parent_path_id.is_(None),
            Delivery.run_id == run.id,
            Delivery.active.is_(True),
            Delivery.state == "reserved",
            Message.source_run_id == item.sender_run_id,
            Message.team_id == Team.id,
            Message.kind == "question",
            Message.decision == "open",
            Message.state == "reserved",
        )
    )
    return bool(match and str(match) == meta[ACTIVATION])


async def retire(db: AsyncSession, run: ConversationRun, request_id: UUID) -> None:
    """Only a separate turn delivers an idle parent's question under a new request."""
    from app.team.lifecycle import close_delivery, settle

    record = (
        await db.execute(
            select(Team, Message)
            .join(Delivery, Delivery.team_id == Team.id)
            .join(Message, Message.id == Delivery.message_id)
            .join(Task, Task.id == Delivery.task_id)
            .options(defer(Message.body), defer(Message.body_digest))
            .where(
                Delivery.run_id == run.id,
                Delivery.active.is_(True),
                Team.conversation_id == run.conversation_id,
                Team.request_id != request_id,
                Task.team_id == Team.id,
                Task.mode == "root",
                Message.recipient_id == Task.id,
                Message.kind == "question",
                same_private_scope(Team, run),
            )
            .with_for_update(of=Team)
        )
    ).one_or_none()
    if record:
        team, q = record
        if q.required:
            await settle(db, team, stop=q.sender_id)
        else:
            await close_delivery(db, q, "canceled")
            if q.decision == "open":
                team.held_replies -= 1
                q.decision = "canceled"
            await db.flush()
