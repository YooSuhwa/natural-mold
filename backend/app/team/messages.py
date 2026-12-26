from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, utc
from app.chat_recovery.fence import RunFence
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.execution_contract import Continuation
from app.models.team import Message, Task, Team
from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait
from app.services.execution_contract.identity import ContractError, digest
from app.team.access import (
    Bound,
    clock,
    deny,
    lock_team,
    owner,
    pair,
    resolve,
    screen,
    screen_message,
)
from app.team.contract import action, deadline, new_reference, validate_text


@dataclass(frozen=True, slots=True)
class TeamSession:
    team_id: UUID
    task_id: UUID
    fence: RunFence
    pins: dict[UUID, Pins]
    activation: UUID | None = None

    async def bind(
        self, db: AsyncSession, team: Team, task_id: UUID, operation: str, *, accepted: bool = False
    ) -> Bound:
        proof = self.pins.get(task_id)
        if not proof or proof.context != self.fence.tenant:
            raise deny()
        return await resolve(db, team, task_id, proof, operation, accepted=accepted)

    async def begin(self, db: AsyncSession) -> tuple[Team, Bound]:
        team = await lock_team(db, self.fence.tenant, self.team_id, self.fence)
        if self.activation:
            from app.team.activation import bound_turn

            target = await self.bind(db, team, self.task_id, "read")
            sender = await bound_turn(db, self, target)
        else:
            sender = await self.bind(db, team, self.task_id, "send")
        if sender.run.id != self.fence.run_id or self.fence.contract_version != 1:
            raise deny()
        return team, sender


async def blockers(db: AsyncSession, target: Bound) -> tuple[bool, datetime | None]:
    conv = await db.get_one(Conversation, target.task.conversation_id, populate_existing=True)
    pending = await db.scalar(
        select(Continuation.continuation_id)
        .where(
            Continuation.request_id == target.participant.request_id,
            Continuation.target_run_id == target.run.id,
            Continuation.wait_kind.in_(("approval", "connection")),
            Continuation.consumed_at.is_(None),
        )
        .limit(1)
    )
    wait = await db.scalar(
        select(ToolConnectionWait.expires_at)
        .where(ToolConnectionWait.conversation_id == conv.id, ToolConnectionWait.status.in_(ACTIVE))
        .order_by(ToolConnectionWait.expires_at)
        .limit(1)
    )
    parked = (target.run.metadata_json or {}).get("team_reply_wait")
    matching = (
        isinstance(parked, dict)
        and parked.get("task") == str(target.task.id)
        and parked.get("question") == str(target.task.waiting_for)
        and target.task.interrupt
        and target.task.interrupt == target.run.interrupt_id
    )
    return bool(
        conv.queue_paused
        or pending
        or wait
        or (target.run.status == "interrupted" and not matching)
    ), utc(wait) if wait else None


async def question(db: AsyncSession, team: Team, qid: UUID) -> Message:
    q = await db.scalar(
        select(Message)
        .filter_by(team_id=team.id, id=qid, kind="question")
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not q:
        raise deny()
    return q


async def teammates(db: AsyncSession, s: TeamSession) -> list[dict[str, str]]:
    team, sender = await s.begin(db)
    result = []
    for task in await db.scalars(select(Task).filter_by(team_id=team.id).order_by(Task.number)):
        if task.id == s.task_id:
            continue
        try:
            target = await s.bind(db, team, task.id, "read")
            pair(sender, target)
        except ContractError:
            continue
        label, _, _ = await screen(db, target, sender, display(task))
        member = {"id": str(task.id), "name": label}
        if task.mode == "delegated" and target.participant.actor_agent_id:
            description = await db.scalar(
                select(Agent.description).filter_by(
                    id=target.participant.actor_agent_id,
                    org_id=task.org_id,
                    tenant_id=task.tenant_id,
                )
            )
            first = (description or "").partition("\n")[0]
            prefix = "공개 업무 범위 · "
            if first.startswith(prefix):
                scope = first[len(prefix) :].strip()
                if 0 < len(scope) <= 80 and scope.isprintable():
                    member["scope"], _, _ = await screen(db, target, sender, scope)
        result.append(member)
    return result


def display(task: Task) -> str:
    return f"{task.label} {task.number}" if task.number else task.label


async def send(
    db: AsyncSession,
    s: TeamSession,
    call_id: str,
    kind: str,
    text: str,
    *,
    to: UUID | None = None,
    question_id: UUID | None = None,
    required: bool = False,
) -> Message:
    if (
        not call_id
        or kind not in ("report", "share", "question", "reply")
        or type(required) is not bool
    ):
        raise deny()
    if kind == "reply":
        if to or not question_id:
            raise deny()
    elif not to or question_id:
        raise deny()
    from app.config import settings

    if not settings.team_messaging_budget:
        raise ContractError("budget_required")
    validate_text(kind, text, required)
    team, sender = await s.begin(db)
    q = await question(db, team, question_id) if question_id else None
    if q and q.recipient_id != sender.task.id:
        raise deny()
    target_id = q.sender_id if q else to
    if not target_id:
        raise deny()
    target = await s.bind(db, team, target_id, "read")
    pair(sender, target, answer=q is not None)
    if s.activation and (not q or q.id != s.activation or kind != "reply" or not q.read_at):
        raise deny()
    if target.task.mode == "root" and target.run.status == "completed" and kind == "question":
        from app.team.parking import price

        if sender.task.mode != "independent":
            raise deny()
        await price(db, team, target.run)
    key = digest([str(team.id), str(sender.task.id), str(sender.participant.request_id), call_id])
    return await record(db, team, sender, target, key, kind, text, required, q)


async def _retire_pending_question(db: AsyncSession, q: Message) -> None:
    if q.state in ("next", "hold", "start", "resume", "reserved"):
        from app.team.lifecycle import close_delivery

        await close_delivery(db, q, "history")


async def record(
    db: AsyncSession,
    team: Team,
    sender: Bound,
    target: Bound,
    key: str,
    kind: str,
    text: str,
    required: bool,
    q: Message | None,
) -> Message:
    from app.team.context import check_context
    from app.team.sources import authorized

    if sender.task.mode == "root" and not await authorized(
        db, sender.pins.context, team.conversation_id, private=False, inputs=True
    ):
        raise deny()
    await check_context(db, sender.pins.context, team, sender=sender.task.id)
    safe, outgoing, incoming, proof = await screen_message(db, sender, target, text)
    validate_text(kind, safe, required)
    fingerprint = digest(
        [str(sender.task.id), str(target.task.id), kind, required, str(q.id if q else None), text]
    )
    existing = await db.scalar(select(Message).filter_by(team_id=team.id, delivery_key=key))
    if existing:
        if existing.args_digest != fingerprint or existing.body != safe:
            raise ContractError("request_conflict")
        return existing
    if (
        kind not in ("skip", "decision")
        and sender.task.state != "running"
        and not (
            kind == "reply"
            and sender.task.mode == "root"
            and sender.task.state == "idle"
            and q
            and q.consuming_run_id == sender.run.id
            and q.read_at
        )
    ):
        raise deny()
    if team.sequence + team.held_replies + (0 if q else 2 if kind == "question" else 1) > 100:
        raise ContractError("message_limit")
    blocked, until = await blockers(db, target)
    now = await clock(db)
    limit = min(utc(team.closes_at), utc(sender.task.deadline), utc(target.task.deadline))
    if now >= limit:
        raise deny()
    expires = limit
    if q:
        expected = "open" if kind == "reply" else "user"
        if (
            q.decision != expected
            or q.sender_id != target.task.id
            or q.recipient_id != sender.task.id
            or utc(q.expires_at) <= now
        ):
            raise deny()
        expires = deadline(utc(q.created_at), now, limit, until)
        await _retire_pending_question(db, q)
        q.accepted_at = now
        q.consume_before = expires
        q.decision = kind
        if target.task.waiting_for == q.id and target.task.interrupt:
            target.run.metadata_json = {
                **(target.run.metadata_json or {}),
                "team_user_decision": False,
            }
        q.version += 1
        team.held_replies -= 1
    elif kind == "question":
        expires = min(limit, now + timedelta(minutes=5))
        team.held_replies += 1
    state = action(
        kind,
        target.task.state,
        blocked=blocked,
        matching=bool(q and target.task.waiting_for == q.id),
    )
    if state == "reject":
        raise deny()
    if state != "history":
        conversation = await db.get_one(Conversation, target.task.conversation_id)
        conversation.memory_external_content_at = conversation.memory_external_content_at or now
    team.sequence += 1
    row = Message(
        id=new_reference(),
        **owner(sender.pins.context),
        team_id=team.id,
        sequence=team.sequence,
        sender_id=sender.task.id,
        recipient_id=target.task.id,
        source_run_id=sender.run.id,
        source_generation=sender.run.owner_generation,
        delivery_key=key,
        args_digest=fingerprint,
        kind=kind,
        body=safe,
        body_digest=digest(safe),
        outgoing_policy=outgoing,
        incoming_policy=incoming,
        required=required,
        question_id=q.id if q else None,
        decision="open" if kind == "question" else None,
        created_at=now,
        expires_at=expires,
        consume_before=expires if q else None,
        state=state,
        sender_checkpoint=sender.task.checkpoint,
        recipient_checkpoint=target.task.checkpoint,
    )
    db.add(row)
    await db.flush()
    from app.conversation_gate.observations import record_input

    await record_input(db, proof)
    return row


async def wait_for_reply(
    db: AsyncSession, s: TeamSession, qid: UUID, *, checkpoint: str, interrupt: str
) -> str:
    if not checkpoint or not interrupt:
        raise deny()
    return await register_wait(db, s, qid, checkpoint=checkpoint, interrupt=interrupt)


async def register_wait(
    db: AsyncSession,
    s: TeamSession,
    qid: UUID,
    *,
    checkpoint: str | None = None,
    interrupt: str | None = None,
) -> str:
    team, sender = await s.begin(db)
    q = await question(db, team, qid)
    task = sender.task
    if q.sender_id != task.id or not q.required or (not checkpoint and task.mode != "independent"):
        raise deny()
    peer = await s.bind(db, team, q.recipient_id, "read")
    pair(sender, peer)
    if q.accepted_at:
        if not q.consume_before or utc(q.consume_before) <= await clock(db):
            raise deny()
        if not (await blockers(db, sender))[0]:
            return "next"
        if task.mode != "independent":
            return "hold"
    elif q.decision not in ("open", "user") or utc(q.expires_at) <= await clock(db):
        raise deny()
    if task.waiting_for:
        if task.waiting_for != qid or (
            checkpoint and (task.checkpoint, task.interrupt) != (checkpoint, interrupt)
        ):
            raise deny()
        return "waiting"
    seen = {task.id}
    cursor = peer.task
    while not q.accepted_at:
        if cursor.id in seen:
            q.decision = "cycle"
            q.state = "closed"
            q.version += 1
            team.held_replies -= 1
            await db.flush()
            return "cycle"
        if not cursor.waiting_for:
            break
        seen.add(cursor.id)
        edge = await question(db, team, cursor.waiting_for)
        if edge.accepted_at:
            break
        cursor = (await s.bind(db, team, edge.recipient_id, "read")).task
    task.state = "waiting"
    task.waiting_for = q.id
    if checkpoint:
        task.checkpoint = checkpoint
    task.interrupt = interrupt
    await db.flush()
    return "waiting"


async def request_user_decision(
    db: AsyncSession, s: TeamSession, qid: UUID, reason: str
) -> Message:
    team, receiver = await s.begin(db)
    q = await question(db, team, qid)
    if s.activation and (
        s.activation != q.id or q.consuming_run_id != s.fence.run_id or not q.read_at
    ):
        raise deny()
    if q.recipient_id != s.task_id or utc(q.expires_at) <= await clock(db):
        raise deny()
    sender = await s.bind(db, team, q.sender_id, "read")
    pair(sender, receiver)
    safe, _, _ = await screen(db, receiver, sender, reason)
    validate_text("decision", safe, False)
    if q.decision == "user" and q.reason == safe:
        return q
    if q.decision != "open":
        raise deny()
    await _retire_pending_question(db, q)
    q.decision = "user"
    if sender.task.waiting_for == q.id and sender.task.interrupt:
        sender.run.metadata_json = {**(sender.run.metadata_json or {}), "team_user_decision": True}
    q.reason = safe
    q.version += 1
    await db.flush()
    return q
