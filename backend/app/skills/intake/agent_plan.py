from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, DecimalException

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.agent_runtime.skill_builder.eval_cancellation import (
    EvalCancellationCheckpoint,
    EvalCancellationPhase,
    EvalRunCancelled,
)
from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.exceptions import AppError
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet
from app.schemas.skill_evaluation import (
    SkillAgentEvaluationEstimateRequest,
    SkillAgentEvaluationRunCreateRequest,
)
from app.services.skill_evaluation_access import SkillEvaluationAccessPlanner
from app.services.skill_evaluation_worker_types import (
    SkillEvaluationContext,
    SkillEvaluationExecutionError,
)

from . import agent_quote, agent_readiness, agent_schedule, evaluation_send, paid
from .agent_materials import AgentMaterials
from .agent_quote import response
from .agent_readiness import availability, preflight
from .agent_schedule import changed
from .evaluation import same_json
from .evaluation_trials import kind_matches, owned_runs
from .evidence import now, utc

__all__ = ["availability", "consent", "estimate", "preflight", "response", "revalidate"]


def _expired() -> AppError:
    return AppError("quote_expired", "견적이 만료됐어요. 새 견적을 확인해 주세요.", 409)


def _quote_changed() -> AppError:
    return AppError(
        "quote_changed", "견적이 바뀌었어요. 비용과 실행 조건을 다시 확인해 주세요.", 409
    )


def _date(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise changed()
    return result.astimezone(UTC)


async def estimate(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    cases: SkillEvaluationSet,
    data: SkillAgentEvaluationEstimateRequest,
) -> dict:
    data.check_case_count(len(cases.evals))
    options = agent_schedule.normalized_options(data)
    path = evaluation_send.NEW_PATH
    base, materials = await agent_quote.build(
        db, ctx, skill, cases, options, direct=path == "legacy"
    )
    await agent_readiness.probe(db, materials.scripts, run_grader=True)
    return agent_quote.signed(base, now() + paid.QUOTE_LIFETIME, path)


def _config(plan: dict, consented_at: datetime) -> dict:
    return {
        "v": 2,
        "quote": plan,
        "budget": plan["cost"],
        "paid_consent": True,
        "external_consent": True,
        "command_consent": True,
        "consented_at": consented_at.isoformat(),
        "baseline_comparison": plan["options"]["baseline_comparison"],
    }


def _accepted(config: dict, plan: dict, pins: dict) -> datetime:
    at = _date(config["consented_at"])
    expires = _date(plan["expires"])
    if not (
        expires - paid.QUOTE_LIFETIME <= at < expires
        and same_json(config, {**_config(plan, at), "pins": pins})
    ):
        raise changed()
    return at


async def consent(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    cases: SkillEvaluationSet,
    data: SkillAgentEvaluationRunCreateRequest,
    *,
    existing: Run | None = None,
) -> dict:
    if not (
        data.paid_consent is True
        and data.external_consent is True
        and data.command_consent is True
        and data.quote_id
        and data.expires_at
        and data.budget_usd is not None
    ):
        raise AppError(
            "consent_required",
            "비용, 외부 전송, 명령 실행에 각각 동의해 주세요.",
            409,
        )
    data.check_case_count(len(cases.evals))
    expires = utc(data.expires_at)
    if now() >= expires:
        raise _expired()
    base, _ = await agent_quote.build(
        db, ctx, skill, cases, agent_schedule.normalized_options(data)
    )
    matches = [
        plan
        for path in evaluation_send.PATHS
        if (plan := agent_quote.signed(base, expires, path))["quote_id"] == data.quote_id
    ]
    at = now()
    if at >= expires:
        raise _expired()
    if (
        expires > at + paid.QUOTE_LIFETIME
        or len(matches) != 1
        or Decimal(base["cost"]) != data.budget_usd
        or (matches[0]["send_path"] == "llm_gateway" and evaluation_send.gateway is None)
    ):
        raise _quote_changed()
    if existing is not None:
        if (
            existing.kind != "agent"
            or not kind_matches(existing)
            or existing.skill_id != skill.id
            or existing.user_id != ctx.user_id
            or existing.evaluation_set_id != cases.id
            or not existing.run_config
        ):
            raise _quote_changed()
        try:
            at = _accepted(existing.run_config, matches[0], paid.pins(skill, cases))
        except (KeyError, AppError, ValueError, TypeError):
            raise _quote_changed() from None
    return _config(matches[0], at)


def _check_time(plan: dict, started: datetime, *, initial: bool) -> None:
    current = now()
    expires = _date(plan["expires"])
    if initial and current >= expires:
        raise _expired()
    if current >= started + timedelta(seconds=plan["timeout"]):
        raise AppError("run_timeout", "실행 제한 시간이 지났어요.", 409)
    if started >= expires or started > current:
        raise changed()


async def _revalidate(
    db: AsyncSession, context: SkillEvaluationContext, *, initial: bool
) -> AgentMaterials | None:
    ctx = context.organization
    if not isinstance(ctx, OrgContext):
        raise changed()
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    run = await db.scalar(
        select(Run)
        .options(undefer("*"))
        .where(
            Run.id == context.run_id,
            Run.skill_id == context.skill_id,
            Run.evaluation_set_id == context.evaluation_set_id,
            Run.kind == "agent",
            Run.id.in_(owned_runs(ctx)),
        )
        .execution_options(populate_existing=True, autoflush=False)
    )
    if not run:
        raise changed()
    if run.status == "cancelled" or run.cancellation_requested_at is not None:
        return None
    if (
        run.status != "running"
        or run.completed_at is not None
        or not run.started_at
        or not kind_matches(run)
        or not same_json(run.run_config, context.config)
    ):
        raise changed()
    plan = context.config["quote"]
    started = utc(run.started_at)
    _check_time(plan, started, initial=initial)
    planner = SkillEvaluationAccessPlanner()
    target = await planner.authorize(db, run)
    skill = target.skill
    cases = await db.scalar(
        select(SkillEvaluationSet)
        .where(
            SkillEvaluationSet.id == context.evaluation_set_id,
            SkillEvaluationSet.skill_id == context.skill_id,
            private_skill_child_predicate(SkillEvaluationSet, ctx),
        )
        .execution_options(populate_existing=True, autoflush=False)
    )
    if (
        target.organization != ctx
        or skill.is_system
        or skill.version != context.skill_version
        or skill.version != run.skill_version
        or not skill.content_hash
        or skill.content_hash != context.skill_content_hash
        or skill.content_hash != run.skill_content_hash
        or not cases
        or not same_json(cases.evals, context.evals)
        or context.baseline_comparison is not plan["options"]["baseline_comparison"]
        or run.runner_version != agent_quote.RUNNER_VERSION
        or run.grader_prompt_version != agent_quote.PROMPT_VERSION
        or run.eval_schema_version != 2
        or run.runner_model != plan["model"]
        or not context.runtime_context
        or context.runtime_context.run_id != str(run.id)
        or not context.runtime_context.requires_sandbox
        or context.runtime_context.descriptors
        != (await planner.runtime_context(db, run, target)).descriptors
        or plan["send_path"] == "llm_gateway"
        and evaluation_send.gateway is None
    ):
        raise changed()
    at = _accepted(context.config, plan, paid.pins(skill, cases))
    if at > started:
        raise changed()
    base, materials = await agent_quote.build(
        db,
        ctx,
        skill,
        cases,
        plan["options"],
        runtime_context=context.runtime_context,
        direct=plan["send_path"] == "legacy",
    )
    verified = agent_quote.signed(base, _date(plan["expires"]), plan["send_path"])
    if not same_json(verified, plan) or not same_json(
        response(verified).model_dump(mode="json"), run.estimate
    ):
        raise changed()
    _check_time(verified, started, initial=initial)
    return materials


async def revalidate(
    db: AsyncSession, context: SkillEvaluationContext, *, initial: bool
) -> AgentMaterials:
    try:
        with db.no_autoflush:
            materials = await _revalidate(db, context, initial=initial)
            if materials is not None and not initial:
                await agent_readiness.probe(db, materials.scripts, run_grader=True)
                materials = await _revalidate(db, context, initial=False)
        if materials is None:
            raise EvalRunCancelled(EvalCancellationCheckpoint(EvalCancellationPhase.START))
        return materials
    except AppError as exc:
        if exc.code in {"quote_expired", "run_timeout", "evaluation_changed"}:
            raise
        raise changed() from None
    except (
        SkillEvaluationExecutionError,
        HTTPException,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        DecimalException,
        OverflowError,
    ):
        raise changed() from None
