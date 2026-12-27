from __future__ import annotations

import asyncio
from datetime import UTC

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.evaluation_sandbox_policy import evaluation_sandbox_reason
from app.agent_runtime.skill_builder.eval_cancellation import EvalRunCancelled
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.execution_contract.identity import ContractError
from app.services.skill_evaluation_worker_types import (
    SkillEvaluationContext,
    SkillEvaluationExecutionError,
)

from . import agent_budget, agent_plan, agent_resources, agent_trial, evidence, rule_grader
from .agent_lifecycle import AgentJob, Stopped
from .agent_materials import AgentMaterials
from .agent_reasons import AGENT_REASONS


def _reason(exc: Exception) -> str:
    if isinstance(exc, EvalRunCancelled):
        return "cancelled"
    if isinstance(exc, TimeoutError):
        return "run_timeout"
    if isinstance(exc, Stopped) and exc.reason in AGENT_REASONS:
        return exc.reason
    if isinstance(exc, (AppError, ContractError)):
        if exc.code in {"quote_expired", "budget_exceeded", "unknown_price", "unknown_limit"}:
            return exc.code
        if exc.code in {"run_timeout", "sandbox_error", "provider_blocked", "provider_over_limit"}:
            return exc.code
        return "evaluation_changed"
    if isinstance(exc, SkillEvaluationExecutionError):
        return "evaluation_changed"
    return "evaluation_interrupted"


async def _prepare(db: AsyncSession, job: AgentJob) -> AgentMaterials:
    job.require_time()
    ready = await agent_plan.revalidate(db, job.context, initial=True)
    await db.commit()
    problem = await evaluation_sandbox_reason(ready.scripts)
    if problem:
        raise Stopped(problem)
    if not await rule_grader.grader_available():
        raise Stopped("grader_unavailable")
    job.require_time()
    return await agent_budget.reserve_run(db, job.context, started_at=job.started_at)


async def _trials(db: AsyncSession, job: AgentJob, events: list[dict]) -> None:
    materials = await _prepare(db, job)
    plan = job.context.config["quote"]
    unavailable = False
    for item in plan["trials"]:
        job.require_time()
        trial = await job.begin_trial(db, item)
        trial_id = trial.id
        deadline = min(job.deadline, asyncio.get_running_loop().time() + plan["trial_timeout"])
        outcome = await agent_trial.evaluate_trial(
            db,
            job.context,
            started_at=job.started_at,
            deadline=deadline,
            materials=materials,
            trial=trial,
        )
        events.extend(outcome.events)
        await job.save_trial(db, trial_id, outcome.values)
        if outcome.stop_reason:
            raise Stopped(outcome.stop_reason)
        failed = outcome.values.get("reason_code") == "sandbox_error"
        if failed and unavailable:
            raise Stopped("sandbox_error")
        unavailable = failed


async def _watch(db: AsyncSession, job: AgentJob, events: list[dict]) -> None:
    job.require_time()
    work = asyncio.create_task(_trials(db, job, events))
    try:
        while not work.done():
            done, _ = await asyncio.wait({work}, timeout=0.5)
            if not done:
                await job.monitor(db)
        await work
    finally:
        if not work.done():
            work.cancel()
        await asyncio.gather(work, return_exceptions=True)


async def _cleanup(db: AsyncSession, job: AgentJob) -> bool:
    if db.in_transaction():
        await db.rollback()
    try:
        return await agent_resources.cleanup_run(db, job.owner, job.id)
    except Exception:
        await db.rollback()
        return False


async def execute(
    db: AsyncSession, context: SkillEvaluationContext, run: SkillEvaluationRun
) -> SkillEvaluationRun:
    owner = context.organization
    if (
        not isinstance(owner, OrgContext)
        or not run.started_at
        or context.run_id != run.id
        or run.kind != "agent"
        or run.user_id != owner.user_id
    ):
        raise SkillEvaluationExecutionError("evaluation_changed")
    quote = context.config.get("quote")
    cap = quote.get("timeout") if isinstance(quote, dict) else None
    seconds = cap if type(cap) is int and 0 < cap <= 3600 else 0
    elapsed = (evidence.now() - run.started_at.replace(tzinfo=UTC)).total_seconds()
    deadline = asyncio.get_running_loop().time() + seconds - max(0, elapsed)
    job = AgentJob(context, owner, run.started_at, deadline)
    events: list[dict] = []
    cleaned = False
    try:
        if not seconds:
            raise Stopped("evaluation_changed")
        async with asyncio.timeout_at(job.deadline):
            await _watch(db, job, events)
            verified = await _cleanup(db, job)
            cleaned = True
            if not verified:
                raise Stopped("sandbox_error")
            return await job.complete(db, events)
    except (asyncio.CancelledError, Exception) as exc:
        if not cleaned:
            await _cleanup(db, job)
        elif db.in_transaction():
            await db.rollback()
        if isinstance(exc, asyncio.CancelledError):
            await job.interrupt(db, events, "evaluation_interrupted")
            raise
        return await job.interrupt(db, events, _reason(exc))
