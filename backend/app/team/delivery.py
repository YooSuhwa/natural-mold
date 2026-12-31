"""Reserve, commit, claim, commit and only then invoke the receiver's model."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, utc
from app.conversation_runs.automatic import automatic_limit_reached
from app.conversation_runs.labels import render
from app.models.execution_contract import Attempt, Reservation
from app.models.organization import Tenant
from app.models.team import Delivery, Message, Team
from app.services.execution_contract.budget import Lifetime, Quote, reserve
from app.services.execution_contract.effects import Intent, claim_effect, plan_effect
from app.services.execution_contract.identity import ContractError, digest
from app.team.access import Bound, clock, deny, owner, pair, require_budget, resolve, screen
from app.team.contract import action
from app.team.messages import TeamSession, blockers, display, question
from app.tenancy.limit_capacity import require_run_capacity


@dataclass(frozen=True)
class Input:
    attempt_id: UUID
    message_id: UUID
    body: str


async def checked_body(db: AsyncSession, row: Message, sender: Bound, target: Bound) -> str:
    pair(sender, target, answer=bool(row.question_id))
    safe, _, _ = await screen(db, sender, target, row.body)
    if safe != row.body or digest(safe) != row.body_digest:
        raise deny()
    return safe


async def shown_name(db: AsyncSession, member: Bound, reader: Bound) -> str:
    return (await screen(db, member, reader, display(member.task)))[0]


def shown(row: Message, sender: str, target: str) -> str:
    """What the receiver's model reads, the same in every request that carries the message."""
    details = {
        "message_id": str(row.id),
        "kind": row.kind,
        "from": sender,
        "to": target,
        "from_id": str(row.sender_id),
        "to_id": str(row.recipient_id),
        "expires_at": utc(row.expires_at).isoformat(),
        "required": "true" if row.required else "false",
    }
    if row.question_id or row.kind == "question":
        details["question_id"] = str(row.question_id or row.id)
    return render("team_message", row.body, details)


async def pending(
    db: AsyncSession, s: TeamSession, mid: UUID, *, batch: frozenset[UUID] = frozenset()
) -> tuple[Team, Bound, Message, str, str]:
    team, target = await s.begin(db)
    return await inspect_pending(db, team, target, mid, s.pins, batch=batch)


async def inspect_pending(
    db: AsyncSession,
    team: Team,
    target: Bound,
    mid: UUID,
    pins: dict[UUID, Pins],
    *,
    batch: frozenset[UUID] = frozenset(),
) -> tuple[Team, Bound, Message, str, str]:
    task = target.task
    row = await db.scalar(
        select(Message)
        .filter_by(team_id=team.id, id=mid, recipient_id=task.id)
        .execution_options(populate_existing=True)
    )
    if not row or row.state not in ("next", "resume", "start", "hold", "reserved") or row.read_at:
        raise deny()
    proof = pins.get(row.sender_id)
    if not proof or proof.context != target.pins.context:
        raise deny()
    sender = await resolve(
        db,
        team,
        row.sender_id,
        proof,
        "send",
        posted_reply=bool(row.question_id and row.kind in ("reply", "decision", "skip")),
        accepted=row.kind in ("share", "report", "reply", "decision", "skip"),
    )
    from app.team.context import check_context

    await check_context(db, target.pins.context, team, sender=row.sender_id, before=row)
    await checked_body(db, row, sender, target)
    now = await clock(db)
    blocked, until = await blockers(db, target)
    if blocked or utc(row.expires_at) <= now or (until and until <= now):
        raise deny()
    q = await question(db, team, row.question_id) if row.question_id else None
    if q:
        if (
            q.sender_id != task.id
            or q.recipient_id != sender.task.id
            or q.decision != row.kind
            or not q.consume_before
            or utc(q.consume_before) <= now
            or not q.accepted_at
        ):
            raise deny()
        await checked_body(db, q, target, sender)
    if row.kind == "question" and row.decision != "open":
        raise deny()
    mode = action(
        row.kind, task.state, blocked=False, matching=bool(q and task.waiting_for == q.id)
    )
    if mode not in ("next", "start", "resume") or task.state == "queued":
        raise deny()
    if mode == "resume" and not (task.interrupt and q and q.required):
        raise deny()
    prior = await db.scalar(
        select(Message.id)
        .where(
            Message.recipient_id == task.id,
            Message.sequence < row.sequence,
            Message.id.not_in(batch),
            Message.state.in_(
                ("next", "hold", "start", "resume", "reserved", "dispatched", "inflight")
            ),
            Message.expires_at > now,
            Message.read_at.is_(None),
        )
        .limit(1)
    )
    if prior and mode != "resume":
        raise deny()
    body = shown(row, await shown_name(db, sender, target), await shown_name(db, target, target))
    plan = digest(
        [
            task.runtime_digest,
            task.branch,
            task.checkpoint,
            task.interrupt,
            str(mid),
            q.version if q else row.version,
            mode,
            body,
        ]
    )
    return team, target, row, plan, body


async def capacity(db: AsyncSession, team: Team, target: Bound) -> None:
    if await automatic_limit_reached(db, team.conversation_id, target.pins.context):
        raise ContractError("automatic_limit")
    tenant = await db.get_one(Tenant, team.tenant_id, populate_existing=True)
    await require_run_capacity(db, team.tenant_id, tenant.limits or {})


async def prepare(db: AsyncSession, s: TeamSession, mid: UUID, quote: Quote) -> Delivery:
    team, target, row, plan, body = await pending(db, s, mid)
    return await reserve_input(
        db, team, target, row, plan, body, quote, target.run.id, s.fence.generation
    )


async def reserve_input(
    db: AsyncSession,
    team: Team,
    target: Bound,
    row: Message,
    plan: str,
    body: str,
    quote: Quote,
    run_id: UUID,
    generation: int,
) -> Delivery:
    task = target.task
    mid = row.id
    budget = require_budget(team)
    old = await db.scalar(select(Delivery).filter_by(team_id=team.id, task_id=task.id, active=True))
    if old and (old.message_id != mid or old.generation != generation or old.run_id != run_id):
        raise deny()
    if not old and task.state != "running":
        if team.automatic >= 10:
            raise ContractError("automatic_limit")
        if run_id == target.run.id:
            await capacity(db, team, target)
    intent = Intent(
        str(mid), f"team:{mid}", "paid", digest(body), plan, "none", str(task.delegation_id)
    )
    effect = await plan_effect(db, target.participant, intent)
    hold = await reserve(
        db, effect, quote, (Lifetime("collaboration", team.id, utc(team.created_at), budget),)
    )
    if old:
        if old.effect_id != effect.effect_id or old.reservation_id != hold.reservation_id:
            raise deny()
        return old
    if task.state != "running":
        team.automatic += 1
    delivery = Delivery(
        **owner(target.pins.context),
        team_id=team.id,
        task_id=task.id,
        message_id=mid,
        run_id=run_id,
        generation=generation,
        attempt=1,
        effect_id=effect.effect_id,
        reservation_id=hold.reservation_id,
        interrupt=task.interrupt,
        active=True,
        state="reserved",
    )
    row.state = "reserved"
    db.add(delivery)
    await db.flush()
    return delivery


async def dispatch_batch(
    db: AsyncSession,
    session: TeamSession,
    team: Team,
    receiver: Bound,
    rows: list[Message],
    plans: list[str],
    items: dict[UUID, str],
) -> None:
    """One model step has one hold. Bind every ordered input to the first delivery."""
    from app.agent_runtime.delegated_child_control import current_delegation_id
    from app.team.parking import price

    task = receiver.task
    delegated = task.mode in ("delegated", "dynamic")
    actor = receiver.participant.actor_agent_id
    if (
        not actor
        or (not delegated and actor != receiver.run.agent_id)
        or current_delegation_id() != (task.delegation_id if delegated else None)
        or task.state != "running"
        or receiver.run.id != session.fence.run_id
    ):
        raise deny()
    quote = await price(db, team, receiver.run, delegated_agent=actor if delegated else None)
    plan = digest(plans)
    if all(row.state in ("next", "hold") for row in rows):
        await reserve_input(
            db,
            team,
            receiver,
            rows[0],
            plan,
            digest(list(items.values())),
            quote,
            receiver.run.id,
            session.fence.generation,
        )
        for row in rows:
            row.state = "reserved"
        await db.commit()
        team, receiver = await session.begin(db)
        checked = set()
        for row, expected in zip(rows, plans, strict=True):
            _, _, current, actual, _ = await pending(db, session, row.id, batch=frozenset(checked))
            if current.state != "reserved" or actual != expected:
                raise deny()
            checked.add(row.id)
        quote = await price(db, team, receiver.run, delegated_agent=actor if delegated else None)
    elif not all(row.state == "reserved" for row in rows):
        raise deny()
    receipt = await db.scalar(
        select(Delivery)
        .filter_by(
            team_id=team.id,
            task_id=receiver.task.id,
            message_id=rows[0].id,
            run_id=session.fence.run_id,
            active=True,
            state="reserved",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not receipt
        or receipt.interrupt
        or not 0 < receipt.generation <= session.fence.generation
        or receiver.task.state != "running"
    ):
        raise deny()
    hold = await db.get_one(Reservation, receipt.reservation_id, populate_existing=True)
    if (
        hold.effect_id != receipt.effect_id
        or hold.rate_version != quote.rate_version
        or hold.max_amount != quote.maximum
    ):
        raise deny()
    if receipt.generation != session.fence.generation:
        if hold.state != "reserved" or await db.scalar(
            select(Attempt.attempt_id).filter_by(effect_id=receipt.effect_id).limit(1)
        ):
            raise deny()
        require_budget(team)
        receipt.generation = session.fence.generation
    claim = await claim_effect(
        db, receipt.effect_id, session.fence, plan, pins=receiver.pins, paid=True
    )
    if not claim.send:
        raise deny()
    receipt.state = "dispatched"


async def dispatch(db: AsyncSession, s: TeamSession, mid: UUID) -> Input:
    return await _dispatch(db, s, mid, sealed=False)


async def _dispatch(db: AsyncSession, s: TeamSession, mid: UUID, *, sealed: bool) -> Input:
    team, target, row, plan, body = await pending(db, s, mid)
    require_budget(team)
    task = target.task
    receipt = await db.scalar(
        select(Delivery)
        .filter_by(team_id=team.id, task_id=task.id, message_id=mid, active=True, state="reserved")
        .execution_options(populate_existing=True)
    )
    if (
        (task.state == "waiting") != sealed
        or not receipt
        or receipt.interrupt != task.interrupt
        or receipt.generation != s.fence.generation
        or receipt.run_id != target.run.id
        or row.state != "reserved"
        or not team.budget
    ):
        raise deny()
    if task.state != "running":
        await capacity(db, team, target)
    from app.agent_runtime.delegated_child_control import current_delegation_id

    if current_delegation_id() != (task.delegation_id if task.mode == "delegated" else None):
        raise deny()
    claim = await claim_effect(db, receipt.effect_id, s.fence, plan, pins=target.pins, paid=True)
    if not claim.send:
        raise deny()
    receipt.state = row.state = "dispatched"
    await db.flush()
    return Input(claim.attempt_id, mid, body)


async def confirm(db: AsyncSession, s: TeamSession, item: Input, checkpoint: str) -> None:
    team, target = await s.begin(db)
    task = target.task
    receipt = await db.scalar(
        select(Delivery)
        .join(Attempt, Attempt.effect_id == Delivery.effect_id)
        .where(
            Attempt.attempt_id == item.attempt_id,
            Attempt.participant_id == task.participant_id,
            Delivery.team_id == team.id,
            Delivery.task_id == task.id,
            Delivery.message_id == item.message_id,
            Delivery.run_id == target.run.id,
            Delivery.generation == s.fence.generation,
        )
        .execution_options(populate_existing=True)
    )
    if not receipt or not checkpoint:
        raise deny()
    row = await db.get_one(Message, item.message_id, populate_existing=True)
    if receipt.state == "consumed" and row.consuming_checkpoint == checkpoint:
        return
    if not receipt.active or receipt.state != "dispatched" or row.state != "dispatched":
        raise deny()
    row.read_at = await clock(db)
    row.consuming_run_id = target.run.id
    row.consuming_checkpoint = checkpoint
    row.state = receipt.state = "consumed"
    receipt.active = False
    if task.waiting_for == row.question_id and row.question_id:
        task.waiting_for = None
        task.interrupt = None
    task.state = "running"
    task.checkpoint = checkpoint
    await db.flush()
