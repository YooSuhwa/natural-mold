from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.conversation_child_task import ConversationChildTask
from app.models.execution_contract import Participant
from app.models.independent_chat_job import IndependentChatJob
from app.models.team import Message, Task, Team
from app.team.access import _child, deny, owner
from app.team.lifecycle import settle


async def lock_question_child(
    db: AsyncSession, ctx: OrgContext, cid: UUID, team_id: UUID, qid: UUID
) -> tuple[UUID, ConversationChildTask | IndependentChatJob | None]:
    from app.services.child_tasks_api import lock_child_for_cancel

    row = (
        await db.execute(
            select(Task, Participant, Team)
            .join(Team, Team.id == Task.team_id)
            .join(Participant, Participant.participant_id == Task.participant_id)
            .join(Message, Message.sender_id == Task.id)
            .where(
                Task.tenant_id == ctx.tenant_id,
                Task.org_id == ctx.org_id,
                Task.user_id == ctx.user_id,
                Task.mode.in_(("delegated", "independent", "dynamic")),
                Team.conversation_id == cid,
                Task.team_id == team_id,
                Message.team_id == team_id,
                Message.id == qid,
                Message.kind == "question",
            )
        )
    ).one_or_none()
    if not row:
        raise deny()
    task, actor, team = row
    if task.mode == "independent":
        from app.services.independent_job_cancellation import get_cancelable_job
        from app.services.independent_job_runs import current_job_run
        from app.team.context import authorize_conversations

        await authorize_conversations(db, ctx, [team])
        job = await get_cancelable_job(db, cid, task.delegation_id, ctx)
        run = await current_job_run(db, job, ctx, lock=True)
        if (
            not run
            or run.id != actor.run_id
            or (
                run.status != "running"
                and not (
                    run.status == "interrupted"
                    and task.waiting_for == qid
                    and task.interrupt
                    and task.interrupt == run.interrupt_id
                    and (run.metadata_json or {}).get("team_reply_wait")
                )
            )
            or run.conversation_id != task.conversation_id
            or job.cancel_requested_at
        ):
            raise deny()
        return task.id, job
    if task.conversation_id != cid:
        raise deny()
    if task.mode == "dynamic":
        # No stored child agent. The caller rechecks the task and decision
        # under the team lock before retiring the attempt.
        if task.waiting_for != qid or task.id != task.delegation_id:
            raise deny()
        return task.id, None
    child = await _child(db, actor, task.delegation_id)
    try:
        current = await lock_child_for_cancel(db, cid, child.id, ctx)
    except AppError as exc:
        if exc.status in (403, 404, 409):
            raise deny() from exc
        raise
    if current.status != "running" or current.current_run_id != actor.run_id:
        raise deny()
    return task.id, current


async def close_child_exchange(
    db: AsyncSession, ctx: OrgContext, cid: UUID, child: ConversationChildTask
) -> None:
    delegation = uuid5(uuid5(child.child_agent_id, child.checkpoint_ns), child.tool_call_id)
    task = await db.scalar(
        select(Task)
        .filter_by(**owner(ctx), conversation_id=cid, delegation_id=delegation, mode="delegated")
        .join(Participant, Participant.participant_id == Task.participant_id)
        .where(
            Participant.run_id == child.current_run_id,
            Participant.actor_agent_id == child.child_agent_id,
        )
    )
    if not task:
        return
    team = await db.scalar(
        select(Team)
        .filter_by(**owner(ctx), id=task.team_id, conversation_id=cid, closed=False)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if team:
        await settle(db, team, stop=task.id)


async def close_job_exchange(db: AsyncSession, ctx: OrgContext, job: IndependentChatJob) -> None:
    task = await db.scalar(
        select(Task).filter_by(
            **owner(ctx),
            mode="independent",
            delegation_id=job.id,
            conversation_id=job.child_conversation_id,
        )
    )
    if not task:
        return
    team = await db.scalar(
        select(Team)
        .filter_by(
            **owner(ctx), id=task.team_id, conversation_id=job.parent_conversation_id, closed=False
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if team:
        await settle(db, team, stop=task.id)
