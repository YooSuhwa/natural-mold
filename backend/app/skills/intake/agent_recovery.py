import logging
from collections.abc import AsyncIterator, Callable
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.skill_binding_scope import skill_child_parent
from app.database import (
    SessionScopeError,
    async_session,
    bind_tenant,
    platform_session,
    session_org,
    tenant_session,
)
from app.models.execution_contract import Participant
from app.models.skill import Skill
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationCleanup as Cleanup
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.execution_contract.evaluation import finish_evaluation
from app.services.execution_contract.identity import ContractError
from app.services.skill_evaluation_worker_leader import claim_recovery, own_evaluation
from app.services.skill_evaluation_worker_state import record_run_audit
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError

from .agent_budget import usage_for_run
from .agent_reasons import AGENT_REASONS
from .agent_resources import cleanup_run
from .agent_summary import build_recovered_result, usage_for_trial
from .evaluation_trials import cleanup_query, owned_runs, trial_query, trial_scope

SessionFactory = Callable[[], AsyncSession] | None
_PAGE_SIZE = 100
logger = logging.getLogger(__name__)


def _parents():
    return (
        select(Run.id, Skill.org_id, Skill.tenant_id, Run.user_id)
        .join(Skill, skill_child_parent(Run))
        .join(EvaluationSet, EvaluationSet.id == Run.evaluation_set_id)
        .where(
            Run.kind == "agent",
            Skill.is_system.is_(False),
            Skill.tenant_id.is_not(None),
            Skill.org_id.is_not(None),
            skill_child_parent(EvaluationSet),
        )
    )


async def cancel_running(db: AsyncSession, run: Run) -> int:
    """The API already holds the parent lock and commits cancellation and audit together."""
    if run.kind != "agent":
        return 0
    if run.status not in ("queued", "running", "grading", "cancelled"):
        raise SkillEvaluationExecutionError("evaluation_changed")
    parent = (await db.execute(_parents().where(Run.id == run.id))).one_or_none()
    if not parent or parent.user_id != run.user_id:
        raise SkillEvaluationExecutionError("evaluation_changed")
    ctx = OrgContext(parent.org_id, parent.tenant_id, parent.user_id)
    if session_org(db) not in (None, ctx.org_id):
        raise SkillEvaluationExecutionError("evaluation_changed")
    try:
        await bind_tenant(db, ctx)
    except SessionScopeError:
        raise SkillEvaluationExecutionError("evaluation_changed") from None
    return await interrupt_running(db, ctx, run.id, "cancelled")


async def interrupt_running(db: AsyncSession, ctx: OrgContext, run_id: UUID, reason: str) -> int:
    run = await db.scalar(
        select(Run)
        .options(load_only(Run.id, Run.user_id, Run.completed_at, Run.status, Run.run_config))
        .where(Run.id == run_id, Run.kind == "agent", Run.id.in_(owned_runs(ctx)))
        .with_for_update()
    )
    if run is None:
        raise SkillEvaluationExecutionError("evaluation_changed")
    reason = reason if reason in AGENT_REASONS else "evaluation_interrupted"
    if run.status == "cancelled":
        reason = "cancelled"
    closed = await _close_running(db, ctx, run, reason)
    await _restore_metrics(db, ctx, run, reason, summarize=run.status == "cancelled")
    return closed


async def _close_running(db: AsyncSession, ctx: OrgContext, run: Run, reason: str) -> int:
    closed = await db.scalars(
        update(Trial)
        .where(trial_scope(ctx, run.id), Trial.status == "running")
        .values(
            status="unmeasured",
            passed=None,
            reason_code=reason,
            completed_at=run.completed_at or utc_now_naive(),
        )
        .returning(Trial.id)
    )
    return len(closed.all())


async def _restore_metrics(
    db: AsyncSession, ctx: OrgContext, run: Run, reason: str, *, summarize: bool
) -> None:
    query = trial_query(ctx, run.id).options(
        load_only(
            Trial.id,
            Trial.run_id,
            Trial.tenant_id,
            Trial.org_id,
            Trial.user_id,
            Trial.case_index,
            Trial.repeat_index,
            Trial.arm,
            Trial.status,
            Trial.reason_code,
            Trial.passed,
            Trial.duration_ms,
            Trial.model_calls,
            Trial.tokens_in,
            Trial.tokens_out,
            Trial.cost_usd,
        )
    )
    trials = list(await db.scalars(query))
    if not trials:
        return
    events = await usage_for_run(db, ctx, run.id)
    for trial in trials:
        if trial.status != "unmeasured" or trial.reason_code != reason:
            continue
        calls, incoming, outgoing, cost = usage_for_trial(trial, events)
        if calls is None or calls < (trial.model_calls or 0):
            continue
        trial.model_calls = calls
        if trial.tokens_in is None:
            trial.tokens_in = incoming
        if trial.tokens_out is None:
            trial.tokens_out = outgoing
        if trial.cost_usd is None:
            trial.cost_usd = cost
    if summarize:
        result = build_recovered_result(run, trials, reason_code=reason, ctx=ctx, events=events)
        run.summary = result.summary
        run.benchmark = result.benchmark
        run.case_results = list(result.case_results)
        run.usage = result.usage
    await db.flush()


def _unsettled(ctx: OrgContext):
    from app.services.skill_evaluation_worker_tenants import _open_evaluations

    return _open_evaluations().where(
        Participant.tenant_id == ctx.tenant_id,
        Participant.org_id == ctx.org_id,
        Participant.caller_user_id == ctx.user_id,
    )


async def _groups(factory: SessionFactory) -> AsyncIterator[tuple[OrgContext, list[UUID]]]:
    last = None
    while True:
        query = _parents().order_by(Run.id).limit(_PAGE_SIZE)
        if last is not None:
            query = query.where(Run.id > last)
        async with platform_session(
            "skill_evaluation.reconcile", maker=factory or async_session
        ) as db:
            rows = (await db.execute(query)).all()
        if not rows:
            return
        groups: dict[OrgContext, list[UUID]] = {}
        for run_id, org, tenant, owner in rows:
            groups.setdefault(OrgContext(org, tenant, owner), []).append(run_id)
        for ctx, ids in groups.items():
            yield ctx, ids
        if len(rows) < _PAGE_SIZE:
            return
        last = rows[-1].id


def _pending(ctx: OrgContext):
    running = select(Trial.run_id).where(trial_scope(ctx, None), Trial.status == "running")
    resources = (
        select(Cleanup.run_id)
        .join(Trial, (Trial.id == Cleanup.trial_id) & (Trial.run_id == Cleanup.run_id))
        .where(private_scope_predicate(Cleanup, ctx), trial_scope(ctx, None))
    )
    return or_(
        Run.status.in_(("running", "grading")),
        (Run.status == "queued") & Run.cancellation_requested_at.is_not(None),
        Run.cleanup_pending,
        Run.id.in_(running),
        Run.id.in_(resources),
        Run.id.in_(_unsettled(ctx)),
    )


async def _recover_one(db: AsyncSession, ctx: OrgContext, run_id: UUID) -> bool:
    if not await claim_recovery(db, run_id):
        return False
    run = await db.scalar(
        select(Run)
        .options(
            load_only(
                Run.id,
                Run.user_id,
                Run.kind,
                Run.status,
                Run.cleanup_pending,
                Run.completed_at,
                Run.cancellation_requested_at,
                Run.summary,
                Run.run_config,
                Run.skill_id,
                Run.evaluation_set_id,
            )
        )
        .where(
            Run.id == run_id,
            Run.kind == "agent",
            Run.id.in_(owned_runs(ctx)),
            _pending(ctx),
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if run is None:
        return False
    cancelled = run.status == "cancelled" or run.cancellation_requested_at is not None
    reason = "cancelled" if cancelled else "evaluation_interrupted"
    interrupted = run.status in ("queued", "running", "grading")
    if interrupted:
        run.status = "cancelled" if cancelled else "failed"
        run.completed_at = utc_now_naive()
        run.summary = {"reason_code": reason}
        if not cancelled:
            run.error_message = reason
            await record_run_audit(
                db,
                run,
                "skill_evaluation.run_fail",
                outcome="failure",
                metadata={"reason_code": reason},
            )
    closed = await _close_running(db, ctx, run, reason)
    open_request = await db.scalar(_unsettled(ctx).where(Participant.job_id == run_id))
    cleanup = run.cleanup_pending or await db.scalar(select(cleanup_query(ctx, run_id).exists()))
    if open_request:
        await finish_evaluation(db, ctx, run_id)
        await db.refresh(run, ("run_config",))
    if interrupted or closed or open_request:
        await _restore_metrics(db, ctx, run, reason, summarize=interrupted or cancelled)
    await db.commit()
    changed = interrupted or bool(closed) or bool(open_request)
    if cleanup:
        async with own_evaluation(db, run_id) as acquired:
            if acquired and await cleanup_run(db, ctx, run_id):
                changed = True
    return changed


async def recover_agents(session_factory: SessionFactory = None) -> int:
    """Only parent IDs cross companies. Recheck pending work in the original owner session."""
    count = 0
    async for ctx, ids in _groups(session_factory):
        async with tenant_session(ctx, maker=session_factory or async_session) as db:
            targets = list(
                await db.scalars(
                    owned_runs(ctx).where(Run.id.in_(ids), Run.kind == "agent", _pending(ctx))
                )
            )
        for run_id in targets:
            async with tenant_session(ctx, maker=session_factory or async_session) as db:
                try:
                    count += int(await _recover_one(db, ctx, run_id))
                except (ContractError, SQLAlchemyError, SkillEvaluationExecutionError):
                    await db.rollback()
                    logger.warning("Evaluation recovery deferred", extra={"run_id": str(run_id)})
    return count
