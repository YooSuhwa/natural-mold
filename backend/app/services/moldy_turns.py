"""Choose one eligible owner per company, then recheck and admit under the company lock."""

import logging
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.async_tasks.service import handed
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.moldy_turns import WAITING, next_turns
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.conversation_runs.jobs import enqueue_run
from app.database import platform_session, tenant_session
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyRequest, MoldyStep, MoldyWork
from app.schemas.moldy import MainContext, TaskArgs, WorkRequest
from app.services.conversation_run_queue_launch import launch_claimed_input
from app.services.independent_jobs import AcceptedJob
from app.services.moldy_tasks import start_task
from app.services.moldy_work_target import changed

logger = logging.getLogger(__name__)


async def dispatch(db: AsyncSession, ctx: OrgContext, uid: UUID) -> AcceptedJob | None:
    await require_private_actor(db, ctx)
    row = (
        await db.execute(
            select(MoldyWork, MoldyStep, MoldyRequest)
            .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
            .join(MoldyRequest, MoldyRequest.target_id == MoldyWork.id)
            .where(
                private_scope_predicate(MoldyWork, ctx),
                private_scope_predicate(MoldyStep, ctx),
                private_scope_predicate(MoldyRequest, ctx),
                MoldyWork.id == uid,
                MoldyWork.operation == "task.start",
                MoldyWork.execution_mode.in_(("self", "delegated")),
                MoldyRequest.operation == MoldyWork.operation,
                MoldyWork.state.in_(WAITING),
                MoldyStep.independent_job_id.is_(None),
            )
        )
    ).one_or_none()
    if not row:
        return None
    work, step, request = row
    if not step.original_run_id or not step.target_version or work.main_generation is None:
        raise changed()
    execution = await db.scalar(
        select(ConversationRun.conversation_id).where(
            private_run_predicate(ctx), ConversationRun.id == step.original_run_id
        )
    )
    if execution is None or request.main_generation != work.main_generation:
        raise changed()
    from app.schemas.moldy import DelegationRef

    delegation = None
    if work.execution_mode == "delegated":
        if not request.execution_request_id or not step.args_ref:
            raise changed()
        delegation = DelegationRef(
            target_id=request.execution_request_id, confirmation_id=step.args_ref
        )
    data = WorkRequest(
        request_id=request.request_id,
        conversation_id=execution,
        operation="task.start",
        main=MainContext(
            main_conversation_id=work.conversation_id,
            main_generation=work.main_generation,
            context_revision=int(step.target_version),
            checkpoint_id=None,
        ),
        typed_args=TaskArgs(
            instruction_ref=step.original_run_id, format="text", delegation=delegation
        ),
    )
    _, accepted = await start_task(db, ctx, data, waiting_id=uid)
    return accepted if isinstance(accepted, AcceptedJob) else None


async def reject_turn(db: AsyncSession, ctx: OrgContext, uid: UUID) -> None:
    row = (
        await db.execute(
            select(MoldyWork, MoldyStep)
            .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
            .where(
                private_scope_predicate(MoldyWork, ctx),
                private_scope_predicate(MoldyStep, ctx),
                MoldyWork.id == uid,
                MoldyWork.state.in_(WAITING),
                MoldyStep.independent_job_id.is_(None),
            )
            .with_for_update()
        )
    ).one_or_none()
    if row:
        work, step = row
        work.revision += 1
        work.state = step.state = "failed"
        step.error_code = "MOLDY_TASK_UNAVAILABLE"
        await db.commit()


async def assign(ctx: OrgContext, uid: UUID) -> None:
    worker = await handed()
    async with tenant_session(ctx) as db:
        try:
            accepted = await dispatch(db, ctx, uid)
        except (AppError, HTTPException) as exc:
            status = exc.status if isinstance(exc, AppError) else exc.status_code
            if status not in (400, 401, 403, 404, 409, 422):
                raise
            await db.rollback()
            await reject_turn(db, ctx, uid)
            return
        if not accepted or not accepted.input_id:
            return
        if worker:
            await enqueue_run(db, ctx, run_id=accepted.job.child_run_id, input_id=accepted.input_id)
        await db.commit()
        if not worker:
            await launch_claimed_input(accepted.input_id)


_after: UUID | None = None


async def recover_turns() -> None:
    global _after
    async with platform_session("scheduler.moldy_turns") as db:
        selected = await next_turns(db, _after)
    _after = selected[-1][0].tenant_id if len(selected) == 32 else None
    for ctx, uid in selected:
        try:
            await assign(ctx, uid)
        except Exception as exc:
            logger.warning("Moldy turn deferred work=%s error=%s", uid, type(exc).__name__)
