"""Park only the assignment. Parent and peer tools must stay able to answer."""

import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.async_tasks.slots import split_slot_available
from app.authz.execution_access import utc
from app.chat_recovery.fence import open_run_session
from app.models.team import Message, Task
from app.team.access import clock, deny, resolve, stored_pins
from app.team.messages import TeamSession, blockers, question, register_wait
from app.team.split import Launch, locked, retry_slot
from app.team.split_proof import seal


async def park(db: AsyncSession, s: TeamSession, item: Launch, q: Message) -> bool:
    team, root, row, attempt = await locked(db, s.fence, s.team_id, item.key, item.lease)
    sender = await s.bind(db, team, s.task_id, "send")
    target = await s.bind(db, team, q.recipient_id, "read")
    if (
        row.state != "running"
        or attempt.state != "executing"
        or item.delegation != sender.task.delegation_id
        or sender.task.waiting_for
        or target.task.mode not in ("root", "dynamic", "delegated")
        or q.state != "next"
    ):
        raise deny()
    if await register_wait(db, s, q.id, checkpoint=item.namespace) != "waiting":
        raise deny()
    sender.task.state = "running"
    row.state = attempt.state = "waiting"
    attempt.authority_digest = seal(row, attempt, item.lease.digest)
    await db.flush()
    return q.recipient_id == root.task.id


async def try_resume(item: Launch, qid: UUID) -> bool:
    async with open_run_session(item.fence) as db:
        team, _, row, attempt = await locked(db, item.fence, item.team_id, item.key, item.lease)
        q = await question(db, team, qid)
        ctx = item.fence.tenant
        sender = await resolve(
            db, team, q.sender_id, await stored_pins(db, ctx, team, q.sender_id), "send"
        )
        if (
            row.state != "waiting"
            or attempt.state != "waiting"
            or sender.task.delegation_id != item.delegation
            or sender.task.waiting_for != qid
            or utc(q.consume_before or q.expires_at) <= await clock(db)
            or q.decision not in ("open", "user", "reply", "decision", "skip")
        ):
            raise deny()
        if not q.accepted_at or (await blockers(db, sender))[0]:
            return False
        reply = await db.scalar(
            select(Message).filter_by(
                team_id=team.id,
                question_id=q.id,
                recipient_id=q.sender_id,
                sender_id=q.recipient_id,
            )
        )
        if not reply or reply.read_at or reply.state not in ("next", "hold"):
            raise deny()
        if not await split_slot_available(db, ctx, team.conversation_id):
            return False
        row.state = "running"
        attempt.state = "executing"
        attempt.authority_digest = seal(row, attempt, item.lease.digest)
        await db.commit()
        return True


async def resume(item: Launch) -> None:
    if qid := item.question:
        async with asyncio.timeout(300):
            while not await try_resume(item, qid):
                await retry_slot(item)
        item.question = None
        item.ready.clear()
        item.notify.clear()


async def waiting_id(db: AsyncSession, team: UUID, delegation: UUID) -> str:
    qid = await db.scalar(
        select(Task.waiting_for).filter_by(team_id=team, delegation_id=delegation)
    )
    if not qid:
        raise deny()
    return str(qid)


async def wait_for_progress(target: Launch, workers: dict[UUID, Launch]) -> None:
    events = [target.ready, *(item.notify for item in workers.values() if item is not target)]
    tasks = [asyncio.create_task(event.wait()) for event in events]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
