from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

from anyio.to_thread import run_sync
from sqlalchemy import Select, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.skill_execution_policy import _MAX_SKILL_TIMEOUT_SECONDS
from app.agent_runtime.skill_sandbox import EvaluationSandboxHooks, cleanup_evaluation_sandbox
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationCleanup as Cleanup
from app.models.skill_evaluation import SkillEvaluationRun as Run

from .agent_workspace import cleanup_workspace
from .evaluation_trials import (
    bind_sandbox,
    cleanup_query,
    owned_runs,
    release_resource,
    reserve_resource,
)

_PENDING_CREATE_WINDOW = timedelta(seconds=_MAX_SKILL_TIMEOUT_SECONDS + 120)


async def _publish(
    db: AsyncSession, operation: Awaitable[bool], *, remaining: Select[tuple[bool]] | None = None
) -> bool:
    try:
        if await operation:
            pending = remaining is not None and await db.scalar(remaining)
            await db.commit()
            return not pending
    except SQLAlchemyError:
        await db.rollback()
        return False
    await db.rollback()
    return False


async def reserve_workspace(
    db: AsyncSession, ctx: OrgContext, run_id: UUID, trial_id: UUID
) -> bool:
    return await _publish(
        db,
        reserve_resource(
            db, ctx, run_id, trial_id, resource_key=trial_id, resource_type="workspace"
        ),
    )


async def release_workspace(
    db: AsyncSession, ctx: OrgContext, run_id: UUID, trial_id: UUID
) -> bool:
    resources = cleanup_query(ctx, run_id).where(Cleanup.trial_id == trial_id)
    return await _publish(
        db, release_resource(db, ctx, run_id, trial_id), remaining=select(resources.exists())
    )


def sandbox_hooks(
    db: AsyncSession,
    ctx: OrgContext,
    run_id: UUID,
    trial_id: UUID,
    authorize: Callable[[list[str]], Awaitable[None]],
) -> EvaluationSandboxHooks:
    registered: set[UUID] = set()

    async def reserve(resource_key: UUID) -> bool:
        saved = await _publish(
            db,
            reserve_resource(
                db, ctx, run_id, trial_id, resource_key=resource_key, resource_type="sandbox"
            ),
        )
        if saved:
            registered.add(resource_key)
        return saved

    async def bind(resource_key: UUID, sandbox_id: str) -> bool:
        if resource_key not in registered:
            return False
        return await _publish(
            db,
            bind_sandbox(db, ctx, run_id, resource_key, sandbox_id),
        )

    async def release(resource_key: UUID) -> bool:
        if resource_key not in registered:
            return False
        removed = await _publish(db, release_resource(db, ctx, run_id, resource_key))
        if removed:
            registered.remove(resource_key)
        return removed

    return EvaluationSandboxHooks(reserve=reserve, bind=bind, release=release, authorize=authorize)


async def cleanup_run(db: AsyncSession, ctx: OrgContext, run_id: UUID) -> bool:
    """The caller holds own_evaluation across each committed resource cleanup."""
    visible = owned_runs(ctx).where(Run.id == run_id, Run.kind == "agent")
    parent = (await db.execute(visible.add_columns(Run.cleanup_pending))).one_or_none()
    if parent is None:
        await db.rollback()
        return False
    records = [
        (item.trial_id, item.resource_key, item.resource_type, item.sandbox_id, item.created_at)
        for item in await db.scalars(cleanup_query(ctx, run_id))
    ]
    await db.commit()
    if not records:
        return not parent.cleanup_pending
    verified = True
    for trial_id, key, resource_type, sandbox_id, created in records:
        try:
            if resource_type == "workspace":
                await run_sync(cleanup_workspace, run_id, trial_id)
                deleted = True
            elif resource_type == "sandbox":
                # An unacknowledged create can still arrive until its maximum lifetime ends.
                waiting = sandbox_id is None and utc_now_naive() < created + _PENDING_CREATE_WINDOW
                deleted = await cleanup_evaluation_sandbox(
                    run_id, trial_id, key, sandbox_id, require_match=waiting
                )
            else:
                deleted = False
        except (AppError, OSError, ValueError):
            deleted = False
        if not deleted or not await _publish(db, release_resource(db, ctx, run_id, key)):
            verified = False
    return verified
