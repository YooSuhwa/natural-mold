"""Resolve a work card to its original execution, including independent job resumes."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.independent_chat_job import IndependentChatJob
from app.models.moldy import MoldyContext, MoldyRequest, MoldyStep, MoldyWork
from app.schemas.moldy import MainContext
from app.services.independent_job_runs import can_read_independent_child_run, current_job_run
from app.services.independent_jobs import owned_run
from app.services.moldy_context import resolve_main_target, stale_context


@dataclass(frozen=True, slots=True)
class WorkTarget:
    work_id: UUID
    step_id: UUID
    revision: int
    instruction_revision: int
    parent_conversation_id: UUID
    parent_run_id: UUID
    job_id: UUID | None
    conversation_id: UUID
    run_id: UUID


def changed() -> ConflictError:
    return ConflictError("MOLDY_WORK_CHANGED", "업무 상태가 바뀌었어요. 대상을 다시 확인해 주세요.")


async def retired_work_receipt(
    db: AsyncSession,
    ctx: OrgContext,
    main: MainContext,
    operation: str,
    request_id: UUID,
) -> tuple[UUID, MoldyRequest]:
    from app.authz.private_actor import require_private_actor
    from app.services.moldy_sessions import address_for, profile_for

    await require_private_actor(db, ctx)
    if not (await effective_setting(db, MOLDY_MAIN, ctx)).value:
        raise conversation_not_found()
    profile = await profile_for(db, ctx)
    if not profile:
        raise conversation_not_found()
    address = await address_for(db, ctx, profile)
    if (
        not address.execution_conversation_id
        or address.main_conversation_id != main.main_conversation_id
        or address.main_generation != main.main_generation
        or address.context_revision is None
        or address.context_revision <= main.context_revision
    ):
        raise stale_context()
    source = await db.scalar(
        select(MoldyContext.execution_conversation_id).where(
            private_scope_predicate(MoldyContext, ctx),
            MoldyContext.profile_id == profile.id,
            MoldyContext.main_conversation_id == main.main_conversation_id,
            MoldyContext.main_generation == main.main_generation,
            MoldyContext.context_revision == main.context_revision,
            MoldyContext.checkpoint_id == main.checkpoint_id,
            MoldyContext.purpose == "main",
            MoldyContext.active.is_(False),
        )
    )
    if not source:
        raise stale_context()
    prior = await db.scalar(
        select(MoldyRequest)
        .join(MoldyWork, MoldyWork.id == MoldyRequest.target_id)
        .where(
            private_scope_predicate(MoldyRequest, ctx),
            private_scope_predicate(MoldyWork, ctx),
            MoldyRequest.operation == operation,
            MoldyRequest.request_id == request_id,
            MoldyRequest.main_generation == main.main_generation,
            MoldyWork.conversation_id == main.main_conversation_id,
            MoldyWork.main_generation == main.main_generation,
        )
        .execution_options(populate_existing=True)
    )
    if not prior:
        raise stale_context()
    await resolve_main_target(db, ctx, source, main, replay=True)
    return source, prior


async def resolve_work_target(
    db: AsyncSession,
    context: OrgContext,
    *,
    main: MainContext,
    work_id: UUID,
    step_id: UUID,
    expected_revision: int,
    inspected: WorkTarget | None = None,
) -> WorkTarget:
    """Resolve before inspection, then pass that immutable snapshot under the execution proof."""
    lock = inspected is not None
    active = await db.scalar(
        select(MoldyContext.execution_conversation_id).where(
            private_scope_predicate(MoldyContext, context),
            MoldyContext.main_conversation_id == main.main_conversation_id,
            MoldyContext.main_generation == main.main_generation,
            MoldyContext.active.is_(True),
            MoldyContext.purpose == "main",
        )
    )
    if active is None:
        raise changed()
    await resolve_main_target(db, context, active, main, lock=lock)
    if inspected is not None:
        from app.authz.organization_execution_proof import live_proof

        proof = live_proof(db)
        if proof is None or not all(
            proof.covers_conversation(cid)
            for cid in (inspected.parent_conversation_id, inspected.conversation_id)
        ):
            raise changed()
    query = (
        select(MoldyWork, MoldyStep)
        .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
        .where(
            private_scope_predicate(MoldyWork, context),
            private_scope_predicate(MoldyStep, context),
            MoldyWork.id == work_id,
            MoldyWork.conversation_id == main.main_conversation_id,
            MoldyStep.id == step_id,
        )
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    row = (await db.execute(query)).one_or_none()
    if row is None:
        raise conversation_not_found()
    work, step = row
    if (
        work.revision != expected_revision
        or work.main_generation != main.main_generation
        or work.state != "running"
        or step.state != "running"
        or step.original_run_id is None
    ):
        raise changed()
    source_id = step.original_run_id
    job_id = step.independent_job_id
    if job_id is None:
        run = await owned_run(db, active, source_id, context)
        parent_id = active
    else:
        statement = (
            select(IndependentChatJob)
            .where(
                private_scope_predicate(IndependentChatJob, context),
                IndependentChatJob.id == job_id,
                IndependentChatJob.parent_run_id == source_id,
            )
            .execution_options(populate_existing=True)
        )
        job = await db.scalar(statement.with_for_update() if lock else statement)
        if job is None:
            raise conversation_not_found()
        parent_id = job.parent_conversation_id
        source = await db.scalar(
            select(MoldyContext.id).where(
                private_scope_predicate(MoldyContext, context),
                MoldyContext.execution_conversation_id == parent_id,
                MoldyContext.main_conversation_id == work.conversation_id,
                MoldyContext.main_generation == work.main_generation,
                MoldyContext.purpose == "main",
            )
        )
        if source is None:
            raise conversation_not_found()
        parent = await owned_run(db, parent_id, source_id, context)
        if parent.agent_id != job.parent_agent_id:
            raise conversation_not_found()
        if job.cancel_requested_at is not None or job.timed_out_at is not None:
            raise changed()
        run = await current_job_run(db, job, context)
        if run is None or not await can_read_independent_child_run(
            db, conversation_id=job.child_conversation_id, run_id=run.id, context=context
        ):
            raise conversation_not_found()
    if run.status not in ("running", "queued") or not run.is_active:
        raise changed()
    result = WorkTarget(
        work.id,
        step.id,
        work.revision,
        work.instruction_revision,
        parent_id,
        source_id,
        job_id,
        run.conversation_id,
        run.id,
    )
    if inspected is not None and result != inspected:
        raise changed()
    return result
