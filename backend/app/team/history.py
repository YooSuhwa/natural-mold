from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.models.conversation import Conversation
from app.models.organization import Organization
from app.models.team import Message, Team
from app.services.execution_contract.identity import ContractError, digest
from app.team.access import Bound, clock, deny, lock_team, owner, pair, resolve, screen, stored_pins
from app.team.context import authorize_conversations, dependencies
from app.team.delivery import checked_body
from app.team.lifecycle import settle
from app.team.messages import display, question, record


class TeamExchange(BaseModel):
    id: UUID
    team_id: UUID
    from_id: UUID
    to_id: UUID
    from_child_task_id: UUID | None = None
    to_child_task_id: UUID | None = None
    sender: str
    recipient: str
    kind: str
    text: str
    reason: str | None
    status: str
    decision: str | None
    required: bool
    question_id: UUID | None
    pending: bool
    version: int
    expires_at: datetime
    created_at: datetime


class TeamEvent(BaseModel):
    message_id: UUID
    previous: str
    cursor: str


class TeamHistory(BaseModel):
    previous: str | None
    events: list[TeamEvent]
    messages: list[TeamExchange]
    cursor: str
    before: UUID | None


class TeamDecisionResult(BaseModel):
    accepted: Literal[True]


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(gt=0, strict=True)
    action: Literal["answer", "skip", "stop"]
    text: str = Field(default="", max_length=4000)


async def history(
    db: AsyncSession,
    ctx: OrgContext,
    conv: Conversation,
    before: UUID | None = None,
    *,
    after: str | None = None,
) -> dict:
    query = select(Team).filter_by(
        **owner(ctx), conversation_id=conv.id, branch=conv.active_branch_checkpoint_id or "default"
    )
    if before:
        previous = await db.scalar(query.filter_by(id=before))
        if not previous:
            raise deny()
        query = query.where(
            or_(
                Team.created_at < previous.created_at,
                and_(Team.created_at == previous.created_at, Team.id < previous.id),
            )
        )
    teams = list(await db.scalars(query.order_by(Team.created_at.desc(), Team.id.desc()).limit(21)))
    await authorize_conversations(db, ctx, teams[:20])
    from app.services.child_tasks_api import readable_child_links

    links: dict[UUID, UUID | None] = {}
    visible = []
    last = None
    index = 0
    for index, team in enumerate(teams):
        if index == 20:
            break
        group = []
        bindings: dict[UUID, Bound] = {}
        seen = set()
        rows = await db.scalars(
            select(Message).filter_by(team_id=team.id, **owner(ctx)).order_by(Message.sequence)
        )
        ordered = list(rows)
        if len(ordered) != team.sequence or any(
            r.sequence != i for i, r in enumerate(ordered, start=1)
        ):
            continue
        for row in ordered:
            if row.question_id and row.question_id not in seen:
                continue
            try:
                if not dependencies(ordered, row.sender_id, row).issubset(seen):
                    continue
                for key in (row.sender_id, row.recipient_id):
                    if key not in bindings:
                        bindings[key] = await resolve(
                            db, team, key, await stored_pins(db, ctx, team, key), "publish"
                        )
                source, target = bindings[row.sender_id], bindings[row.recipient_id]
                body = await checked_body(db, row, source, target)
                reason = row.reason if row.decision == "user" else None
                if reason and (await screen(db, target, source, reason))[0] != reason:
                    continue
                sender, recipient = display(source.task), display(target.task)
                if (await screen(db, source, target, sender))[0] != sender or (
                    await screen(db, source, target, recipient)
                )[0] != recipient:
                    continue
            except (ContractError, GateRejected):
                continue
            now = await clock(db)
            for member in (source, target):
                actor = member.participant.actor_agent_id
                task = member.task
                if task.mode == "delegated" and actor and task.id not in links:
                    links[task.id] = await readable_child_links(
                        db, conv, ctx, member.run.id, actor, task.delegation_id
                    )
            seen.add(row.id)
            effective = utc(row.consume_before or row.expires_at)
            active = not team.closed and now < effective and not source.run.cancel_requested_at
            pending = row.decision == "user" and active and settings.team_messaging_enabled
            state = row.state
            if (
                not active
                and not row.read_at
                and state not in ("canceled", "history", "closed", "review")
            ):
                state = "expired" if now >= effective else "closed"
            group.append(
                {
                    "id": row.id,
                    "team_id": team.id,
                    "from_id": row.sender_id,
                    "to_id": row.recipient_id,
                    "from_child_task_id": links.get(row.sender_id),
                    "to_child_task_id": links.get(row.recipient_id),
                    "sender": sender,
                    "recipient": recipient,
                    "kind": row.kind,
                    "text": body,
                    "reason": reason if pending else None,
                    "status": state,
                    "decision": row.decision,
                    "required": row.required,
                    "question_id": row.question_id,
                    "pending": pending,
                    "version": row.version,
                    "expires_at": effective,
                    "created_at": utc(row.created_at),
                }
            )
            last = team.id
        visible[0:0] = group
    epoch = await db.scalar(select(Organization.authz_epoch).where(Organization.id == ctx.org_id))
    now = await clock(db)
    cursor = digest(
        [
            str(ctx.tenant_id),
            str(ctx.org_id),
            str(ctx.user_id),
            str(conv.id),
            conv.active_branch_checkpoint_id,
            str(before),
            epoch,
            int(now.timestamp()) // 3600,
        ]
    )
    # Chain only the visible projection. A changed decision, masking, policy
    # or missing prefix replaces the cache instead of disclosing a hidden gap.
    offset = 0 if cursor == after else None
    events = []
    for i, entry in enumerate(visible, start=1):
        previous = cursor
        cursor = digest([previous, TeamExchange.model_validate(entry).model_dump(mode="json")])
        events.append(TeamEvent(message_id=entry["id"], previous=previous, cursor=cursor))
        if cursor == after:
            offset = i
    return {
        "messages": visible[offset:],
        "cursor": cursor,
        "events": events[offset:] if offset is not None else [],
        "previous": after if offset is not None else None,
        "before": last if last and index == 20 else None,
    }


async def decide(
    db: AsyncSession, ctx: OrgContext, cid: UUID, team_id: UUID, qid: UUID, choice: Choice
) -> UUID | None:
    stop = None
    if choice.action == "stop" and not choice.text:
        from app.team.cancellation import lock_question_child

        stop = await lock_question_child(db, ctx, cid, team_id, qid)
    team = await lock_team(db, ctx, team_id)
    if team.conversation_id != cid:
        raise deny()
    q = await question(db, team, qid)
    source = await resolve(
        db, team, q.sender_id, await stored_pins(db, ctx, team, q.sender_id), "read"
    )
    target = await resolve(
        db,
        team,
        q.recipient_id,
        await stored_pins(db, ctx, team, q.recipient_id),
        "send",
        owner_decision=q.decision == "user",
    )
    await checked_body(db, q, source, target)
    pair(target, source, answer=True)
    if not q.reason or (await screen(db, target, source, q.reason))[0] != q.reason:
        raise deny()
    if q.decision != "user" or q.version != choice.version or utc(q.expires_at) <= await clock(db):
        raise ContractError("stale")
    if stop:
        from app.child_tasks.persistence import settle_child_status_locked

        task_id, child = stop
        if task_id != q.sender_id:
            raise deny()
        from app.models.independent_chat_job import IndependentChatJob

        if child is None:
            if source.task.mode != "dynamic" or source.task.waiting_for != q.id:
                raise deny()
            await settle(db, team, stop=q.sender_id)
            return None
        if isinstance(child, IndependentChatJob):
            from app.services.independent_job_cancellation import request_job_cancellation

            stopped = await request_job_cancellation(db, child, ctx)
            if stopped != source.run.id and not (
                source.run.status == "interrupted" and child.cancel_requested_at
            ):
                raise deny()
            return None
        await settle_child_status_locked(db, child, status="cancelled")
        await settle(db, team, stop=q.sender_id)
        return None
    if choice.action == "skip" and not q.required and not choice.text:
        text = "이 질문은 확인하지 못했습니다. 결과에 미확인 항목을 표시하세요."
        kind = "skip"
    elif choice.action == "answer" and choice.text.strip():
        text = choice.text
        kind = "decision"
    else:
        raise deny()
    key = digest([str(ctx.user_id), str(q.id), choice.version])
    row = await record(db, team, target, source, key, kind, text, False, q)
    return row.id if row.state in ("resume", "hold") else None
