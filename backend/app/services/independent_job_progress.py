"""What an expanded task card shows: the steps a task took so far and its answer (C1)."""

from __future__ import annotations

from uuid import UUID

from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.authz.independent_job_history import readable_job_conversations
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import resume_not_found
from app.models.independent_chat_job import IndependentChatJob
from app.schemas.independent_chat_job import IndependentJobProgressOut
from app.services.independent_job_runs import describe_job
from app.services.returned_turns import has_team, shown_turns
from app.team.withdrawn import tainted_work

LATEST_STEPS = 5


async def job_progress(
    db: AsyncSession, conversation_id: UUID, job_id: UUID, context: OrgContext
) -> IndependentJobProgressOut:
    """The parent conversation's task, read as its list reads it; anything else is 404."""
    if job_id not in await readable_job_conversations(db, context, job_ids=[job_id]):
        raise resume_not_found()
    row = (
        await db.execute(
            select(IndependentChatJob, has_team(conversation_id)).where(
                private_scope_predicate(IndependentChatJob, context),
                IndependentChatJob.id == job_id,
                IndependentChatJob.parent_conversation_id == conversation_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise resume_not_found()
    job, in_team = row
    if in_team:
        turns = await shown_turns(db, context, conversation_id)
        if job.parent_run_id in turns.denied or job.id in await tainted_work(db, turns.unshown):
            raise resume_not_found()
    view = await describe_job(db, job, context)
    if view is None:
        raise resume_not_found()
    saver = await conversation_checkpointer(str(job.child_conversation_id), context, db=db)
    saved = await run_checkpoint(
        job.child_conversation_id, view.child_run_id, saver=saver, tenant_id=context.tenant_id
    )
    messages = await checkpoint_messages(saver, saved) if saved else []
    steps = [
        call["name"]
        for message in messages
        if isinstance(message, AIMessage)
        for call in message.tool_calls
    ]
    answer = None
    if view.status == "completed":
        from app.async_tasks.results import task_answer

        answer = await task_answer(db, job, context, run_id=view.child_run_id)
    return IndependentJobProgressOut(
        job=view, steps=steps[-LATEST_STEPS:], step_count=len(steps), answer=answer
    )
