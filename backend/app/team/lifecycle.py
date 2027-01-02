from collections.abc import Sequence
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.agent_runtime.conversation_checkpointer import run_answers
from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.team_scope import participant_matches_team
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Effect, Participant, Reservation
from app.models.team import Delivery, Message, Split, Task, Team
from app.services.execution_contract.budget import release
from app.team.access import clock


async def close_delivery(
    db: AsyncSession, row: Message, reason: str, *, answered: bool = False
) -> None:
    """``answered``: an answer came back, and it is unknown whether it saw the message. Without
    one, nothing that the chat keeps can come from the message."""
    if row.read_at:
        return
    receipt = await db.scalar(
        select(Delivery)
        .filter_by(team_id=row.team_id, message_id=row.id, active=True)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if receipt:
        receipt.active = False
        if receipt.state == "reserved":
            effect = await db.get_one(
                Effect, receipt.effect_id, with_for_update=True, populate_existing=True
            )
            hold = await db.get_one(
                Reservation, receipt.reservation_id, with_for_update=True, populate_existing=True
            )
            if effect.state == "planned" and hold.state == "reserved":
                await release(db, hold)
                effect.state = "canceled"
        receipt.state = "review" if receipt.state == "dispatched" else reason
    if row.state == "inflight" and not row.model_output_id and not answered:
        row.consuming_run_id = row.consuming_generation = None
    row.state = "review" if row.state in ("inflight", "dispatched") else reason
    row.version += 1


async def mark_read(
    db: AsyncSession, rows: Sequence[Message], receipt: Delivery, task: Task, checkpoint: str
) -> None:
    receipt.active = False
    receipt.state = "consumed"
    if task.waiting_for and any(row.question_id == task.waiting_for for row in rows):
        task.waiting_for = None
        task.interrupt = None
        task.state = "running"
        task.checkpoint = checkpoint
    now = await clock(db)
    for row in rows:
        row.state = "consumed"
        row.read_at = now
        row.consuming_checkpoint = checkpoint
        row.version += 1


async def _graphs(
    db: AsyncSession, run: ConversationRun, task: Task
) -> list[tuple[str, str] | None]:
    """Where the answers of a member are kept: the chat itself, or the namespace and the tool call
    of a subagent."""
    if task.mode in ("root", "independent"):
        return [None]
    splits = await db.scalars(
        select(Split).filter_by(team_id=task.team_id, delegation_id=task.delegation_id)
    )
    if split := splits.first():
        return [(split.namespace, split.call_id)]
    children = await db.scalars(select(ConversationChildTask).filter_by(current_run_id=run.id))
    return [
        (child.checkpoint_ns, child.tool_call_id)
        for child in children
        if uuid5(uuid5(child.child_agent_id, child.checkpoint_ns), child.tool_call_id)
        == task.delegation_id
    ]


async def record_read(db: AsyncSession, run: ConversationRun) -> None:
    """A run that ends or pauses right after an answer has not recorded what the answer read.

    Its checkpoint tells: an answer that was kept read its messages, and one that was thrown away
    left nothing of them in the chat.
    """
    unsure = (
        Message.consuming_run_id == run.id,
        Message.read_at.is_(None),
        Message.model_output_id.is_not(None),
        Message.state.in_(("inflight", "review")),
    )
    here = select(Task.team_id).filter_by(conversation_id=run.conversation_id)
    teams = set(await db.scalars(select(Message.team_id).where(Message.team_id.in_(here), *unsure)))
    if not teams or not run.org_id or not run.tenant_id or not run.user_id:
        return
    ctx = OrgContext(org_id=run.org_id, tenant_id=run.tenant_id, user_id=run.user_id)
    fresh = {"populate_existing": True}
    for team_id in sorted(teams):
        await db.get_one(Team, team_id, with_for_update=True, populate_existing=True)
        batches: dict[tuple[UUID, str | None], list[Message]] = {}
        for row in await db.scalars(
            select(Message)
            .where(*unsure, Message.team_id == team_id)
            .options(defer(Message.body), defer(Message.body_digest))
            .order_by(Message.sequence)
            .with_for_update()
            .execution_options(**fresh)
        ):
            batches.setdefault((row.recipient_id, row.model_output_id), []).append(row)
        for (task_id, output), rows in batches.items():
            task = await db.get_one(Task, task_id, populate_existing=True)
            for place in await _graphs(db, run, task):
                saved = await run_answers(db, ctx, run.conversation_id, run.id, place)
                receipt = await db.scalar(
                    select(Delivery)
                    .where(Delivery.message_id.in_([row.id for row in rows]))
                    .filter_by(team_id=team_id, task_id=task_id, run_id=run.id)
                    .with_for_update()
                    .execution_options(**fresh)
                )
                if saved and receipt and output in saved[1]:
                    await mark_read(db, rows, receipt, task, saved[0])
                elif saved:
                    for row in rows:
                        await close_delivery(db, row, "review")
                        row.consuming_run_id = row.consuming_generation = None
    await db.flush()


async def settle(
    db: AsyncSession,
    team: Team,
    *,
    stop: UUID | None = None,
    terminal: str | None = None,
    by_user: bool = False,
) -> None:
    """Caller holds the team lock. Posted replies use their own deadline.

    ``by_user``: the user stopped the task, so its parent may be told (``sign_stop``).
    """
    tasks = {
        t.id: t
        for t in await db.scalars(
            select(Task).filter_by(team_id=team.id).execution_options(populate_existing=True)
        )
    }
    now = await clock(db)
    root = next((t for t in tasks.values() if t.mode == "root"), None)
    if (
        terminal == "completed"
        and root
        and any(
            t.mode == "independent"
            and t.state in ("running", "waiting", "queued")
            and utc(t.deadline) > now
            for t in tasks.values()
        )
    ):
        root.state = "idle"
        for t in tasks.values():
            if t.mode == "delegated" and t.state == "running":
                t.state = "completed"
        terminal = None
    if terminal or now >= utc(team.closes_at):
        team.closed = True
    stopped = {
        t.id
        for t in tasks.values()
        if team.closed
        or t.id == stop
        or now >= utc(t.deadline)
        or t.state in ("expired", "canceled", "failed", "completed", "stale")
    }
    rows = (
        await db.scalars(
            select(Message)
            .options(defer(Message.body), defer(Message.body_digest))
            .filter_by(team_id=team.id)
            .order_by(Message.sequence)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    replies = {r.question_id: r for r in rows if r.question_id}
    questions = [q for q in rows if q.kind == "question"]
    retained = {
        reply.id
        for q in questions
        if (reply := replies.get(q.id))
        and q.accepted_at
        and q.decision == reply.kind
        and reply.sender_id == q.recipient_id
        and reply.recipient_id == q.sender_id
        and tasks[reply.sender_id].mode == "independent"
        and tasks[reply.sender_id].state == "completed"
        and now < utc(tasks[reply.sender_id].deadline)
        and stop != reply.sender_id
        and not team.closed
    }
    changed = True
    while changed:
        changed = False
        for q in questions:
            reply = replies.get(q.id)
            if reply and (reply.read_at or reply.state in ("expired", "canceled", "review")):
                continue
            if not reply and q.decision not in ("user", "open"):
                continue
            canceled = q.sender_id in stopped or (
                q.recipient_id in stopped and (not reply or reply.id not in retained)
            )
            limit = q.consume_before if reply else q.expires_at
            if not canceled and limit and now < utc(limit):
                continue
            reason = "canceled" if canceled else "expired"
            if reply:
                await close_delivery(db, reply, reason)
            else:
                q.decision = reason
                team.held_replies -= 1
            q.version += 1
            await close_delivery(db, q, reason)
            sender = tasks[q.sender_id]
            if sender.waiting_for == q.id:
                sender.waiting_for = sender.interrupt = None
            if q.required and sender.id not in stopped:
                sender.state = reason
                stopped.add(sender.id)
                changed = True
    if (
        root
        and root.state == "idle"
        and not any(t.mode == "independent" and t.id not in stopped for t in tasks.values())
    ):
        team.closed = True
        root.state = "completed"
        stopped.add(root.id)
    for row in rows:
        if root and root.state == "idle" and row.recipient_id == root.id and row.state == "next":
            row.state = "start" if row.kind == "question" else "history"
            row.version += 1
        if row.state not in (
            "next",
            "start",
            "resume",
            "hold",
            "reserved",
            "dispatched",
            "inflight",
        ):
            continue
        if (
            (row.sender_id in stopped and row.id not in retained)
            or row.recipient_id in stopped
            or utc(row.expires_at) <= now
        ):
            await close_delivery(
                db, row, "history" if row.kind in ("share", "report") else "canceled"
            )
    if stopped or team.closed:
        from app.models.team import SplitAttempt

        ended = {tasks[tid].delegation_id for tid in stopped}
        for entry in await db.scalars(
            select(Split)
            .filter_by(team_id=team.id)
            .where(Split.state.in_(("queued", "running", "waiting", "done")))
            .with_for_update()
        ):
            if (
                team.closed
                or entry.delegation_id in ended
                or (root and (root.id in stopped or root.state == "idle"))
            ):
                entry.state = "cancelled"
                entry.result = entry.result_digest = None
                for attempt in await db.scalars(
                    select(SplitAttempt).filter_by(invocation_id=entry.id).with_for_update()
                ):
                    attempt.state = "revoked"
                if by_user and stop and entry.delegation_id == tasks[stop].delegation_id:
                    from app.team.split_proof import sign_stop

                    await sign_stop(db, entry)
    for tid in stopped:
        task = tasks[tid]
        task.interrupt = task.waiting_for = None
        if task.state not in ("expired", "canceled", "failed", "completed", "stale"):
            task.state = terminal or ("canceled" if stop == tid else "expired")
        if task.mode == "independent":
            from app.team.parking import retire_wait

            await retire_wait(db, task)
    await db.flush()


async def close_request(
    db: AsyncSession, request_id: UUID, status: str, *, origin: UUID | None = None
) -> None:
    team = await db.scalar(
        select(Team)
        .filter_by(request_id=request_id, closed=False)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if team:
        await settle(db, team, terminal=status)
    if team or not origin:
        return
    row = (
        await db.execute(
            select(Team, Task)
            .join(Task, Task.team_id == Team.id)
            .join(Participant, Participant.participant_id == Task.participant_id)
            .where(
                Team.request_id == origin,
                Participant.request_id == request_id,
                participant_matches_team(),
                Task.mode == "independent",
                Team.closed.is_(False),
            )
            .with_for_update(of=Team)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row:
        team, task = row
        if task.state not in ("expired", "canceled", "failed", "completed", "stale"):
            task.state = status
            await db.flush()
        await settle(db, team, stop=None if status == "completed" else task.id)


async def revoke_pending(db: AsyncSession, ctx: OrgContext, agent_id: UUID) -> None:
    """An independent delegation depends on both parent grants, even for peer traffic."""
    from app.models.independent_chat_job import IndependentChatJob

    await revoke_assignments(db, ctx, agent_id)
    job = IndependentChatJob
    rows = await db.execute(
        select(Team, Task)
        .join(Task, Task.team_id == Team.id)
        .join(job, job.id == Task.delegation_id)
        .where(
            private_scope_predicate(Team, ctx),
            Team.closed.is_(False),
            Task.mode == "independent",
            Task.state == "waiting",
            job.child_conversation_id == Task.conversation_id,
            job.parent_conversation_id == Team.conversation_id,
            (job.parent_agent_id == agent_id) | (job.child_agent_id == agent_id),
        )
        .order_by(Team.id, Task.number)
        .with_for_update(of=Team)
        .execution_options(populate_existing=True)
    )
    for team, task in rows:
        if task.state == "waiting":
            await settle(db, team, stop=task.id)


async def revoke_assignments(db: AsyncSession, ctx: OrgContext, agent_id: UUID) -> None:
    """A revoked parent or registered participant cannot retain a split slot."""
    from app.models.team import SplitAttempt
    from app.team.access import owner

    active = await db.execute(
        select(Team, Split)
        .join(Split, Split.team_id == Team.id)
        .join(ConversationRun, ConversationRun.id == Split.run_id)
        .where(
            private_scope_predicate(Team, ctx),
            Team.closed.is_(False),
            Split.state.in_(("queued", "running", "waiting", "done")),
            (ConversationRun.agent_id == agent_id) | (Split.child_agent_id == agent_id),
        )
        .order_by(Team.id, Split.id)
        .with_for_update(of=Team)
    )
    for team, item in active:
        tid = await db.scalar(
            select(Task.id).filter_by(
                **owner(ctx), team_id=team.id, delegation_id=item.delegation_id
            )
        )
        if tid:
            await settle(db, team, stop=tid)
        else:
            item.state = "cancelled"
            item.result = item.result_digest = None
            for attempt in await db.scalars(
                select(SplitAttempt)
                .filter_by(**owner(ctx), invocation_id=item.id)
                .with_for_update()
            ):
                attempt.state = "revoked"
    await db.flush()
