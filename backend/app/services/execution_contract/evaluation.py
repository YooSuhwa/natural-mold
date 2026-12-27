"""Internal adapter for an authorized skill evaluation, never a chat or a generic job API.

Start each claim in a fresh transaction. Commit the send grant before calling a provider.
An evaluation run is single-use. A new start needs a new run ID, never a recycled grant.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.execution_access import Pins, utc
from app.authz.execution_lock_cursor import ExecutionProofError
from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import require_execution_prefix
from app.authz.scoping import private_scope_predicate
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.exceptions import AppError
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.services.skill_evaluation_access import SkillEvaluationAccessPlanner
from app.services.skill_evaluation_worker_state import RUN_LIFECYCLE_OPTIONS, load_run
from app.services.skill_evaluation_worker_types import (
    SkillEvaluationAuthzUnavailable,
    SkillEvaluationExecutionError,
)
from app.skills.intake.agent_budget import AgentBudget
from app.skills.intake.evaluation_trials import kind_matches
from app.tenancy.limit_usage import company_timezone, load_tenant

from .budget import Quote, reserve
from .effects import Claim, Intent, _claim_locked, plan_effect, retire_evaluation
from .identity import ContractError, Origin, Scope, digest, fingerprints, verify_input
from .operations import cancel_plans


async def _authorize(
    db: AsyncSession, ctx: OrgContext, job_id: UUID
) -> tuple[SkillEvaluationRun, dict[str, str]]:
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    run = await load_run(db, job_id)
    if not run or run.user_id != ctx.user_id:
        raise ContractError("denied")
    try:
        target = await SkillEvaluationAccessPlanner().authorize(db, run)
    except SkillEvaluationAuthzUnavailable as exc:
        raise ContractError("held", retryable=True) from exc
    except SkillEvaluationExecutionError as exc:
        raise ContractError("denied") from exc
    if target.organization != ctx:
        raise ContractError("scope_mismatch")
    try:
        await require_execution_prefix(db, ctx)
    except (AppError, ExecutionProofError) as exc:
        raise ContractError("denied") from exc
    row = (
        await db.execute(
            select(SkillEvaluationRun, Skill, SkillEvaluationSet)
            .options(
                load_only(
                    SkillEvaluationRun.id,
                    SkillEvaluationRun.user_id,
                    SkillEvaluationRun.skill_id,
                    SkillEvaluationRun.kind,
                    SkillEvaluationRun.evaluation_set_id,
                    SkillEvaluationRun.status,
                    SkillEvaluationRun.started_at,
                    SkillEvaluationRun.cancellation_requested_at,
                    SkillEvaluationRun.skill_content_hash,
                    SkillEvaluationRun.skill_version,
                    SkillEvaluationRun.run_config,
                    SkillEvaluationRun.runner_model,
                    SkillEvaluationRun.runner_version,
                    SkillEvaluationRun.grader_prompt_version,
                    raiseload=True,
                ),
                load_only(Skill.id, Skill.content_hash, Skill.version, raiseload=True),
                load_only(SkillEvaluationSet.id, SkillEvaluationSet.evals, raiseload=True),
            )
            .join_from(SkillEvaluationRun, Skill, SkillEvaluationRun.skill_id == Skill.id)
            .join_from(
                SkillEvaluationRun,
                SkillEvaluationSet,
                SkillEvaluationRun.evaluation_set_id == SkillEvaluationSet.id,
            )
            .where(
                SkillEvaluationRun.id == job_id,
                private_skill_child_predicate(SkillEvaluationRun, ctx).correlate(
                    SkillEvaluationRun
                ),
                Skill.id == target.skill.id,
                private_scope_predicate(Skill, ctx),
                SkillEvaluationSet.skill_id == Skill.id,
                private_skill_child_predicate(SkillEvaluationSet, ctx).correlate(
                    SkillEvaluationSet
                ),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not row:
        raise ContractError("denied")
    run, skill, cases = row
    if (
        not kind_matches(run)
        or run.status not in {"running", "grading"}
        or run.cancellation_requested_at
        or not run.started_at
        or not run.skill_content_hash
        or (run.skill_content_hash, run.skill_version) != (skill.content_hash, skill.version)
    ):
        raise ContractError("stale")
    return run, fingerprints(
        [
            str(cases.id),
            cases.evals,
            run.run_config,
            run.skill_content_hash,
            run.skill_version,
            run.started_at.isoformat(),
            run.runner_model,
            run.runner_version,
            run.grader_prompt_version,
        ]
    )


async def bind_evaluation(
    db: AsyncSession,
    ctx: OrgContext,
    job_id: UUID,
    *,
    agent: AgentBudget | None = None,
    initial: bool = False,
) -> Participant:
    """Bind only the persisted creator and authorized skill. Recheck for every new claim."""
    scope = Scope(ctx.tenant_id, ctx.org_id)
    scope.require_active()
    run, inputs = await _authorize(db, ctx, job_id)
    if run.kind == "agent":
        if agent is None:
            raise ContractError("unreserved")
        await agent.verify_run(db, ctx, run)
    elif agent is not None:
        raise ContractError("stale")
    origin = Origin(scope, "skill_evaluation", ctx.user_id, run.skill_id, str(job_id))
    key = origin.key()
    fields = scope.columns()
    request = await db.scalar(
        select(ExecutionRequest)
        .filter_by(**fields, accept_key=key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if request:
        if initial:
            raise ContractError("stale")
        verify_input(request.digest_key_version, request.input_digest, inputs)
        if request.state != "running" or utc(request.deadline) <= datetime.now(UTC):
            raise ContractError("stale")
        return (
            await db.scalars(
                select(Participant).filter_by(
                    **fields,
                    request_id=request.request_id,
                    job_id=job_id,
                    caller_user_id=ctx.user_id,
                )
            )
        ).one()
    if agent is not None and not initial:
        raise ContractError("unreserved")
    tenant = await load_tenant(db, ctx.tenant_id)
    if not tenant or tenant.status != "active" or not run.started_at:
        raise ContractError("denied")
    deadline = utc(run.started_at) + timedelta(days=1)
    if deadline <= datetime.now(UTC):
        raise ContractError("expired")
    version, value = next(iter(inputs.items()))
    request = ExecutionRequest(
        **fields,
        source_kind=origin.kind,
        source_id=origin.source_id,
        target_id=origin.target,
        revision=origin.revision,
        caller_user_id=ctx.user_id,
        accept_key=key,
        input_digest=value,
        digest_key_version=version,
        config_digest=digest([run.skill_content_hash, run.skill_version]),
        deadline=deadline,
        timezone=company_timezone(tenant.settings).key,
        state="running",
    )
    db.add(request)
    await db.flush()
    actor = Participant(
        **fields,
        request_id=request.request_id,
        job_id=run.id,
        path_id=uuid5(request.request_id, str(job_id)),
        run_source="skill_evaluation",
        invoker_type="user",
        caller_user_id=ctx.user_id,
        resource_owner_user_id=ctx.user_id,
        on_behalf_of_user_id=ctx.user_id,
        credential_subject_user_id=ctx.user_id,
        billing_scope="caller",
        policy_version=request.config_digest,
    )
    db.add(actor)
    await db.flush()
    return actor


async def claim_evaluation(
    db: AsyncSession,
    ctx: OrgContext,
    job_id: UUID,
    intent: Intent,
    quote: Quote,
    *,
    agent: AgentBudget | None = None,
) -> Claim:
    """Metered evaluations only. This grant does not permit installing or executing a skill."""
    if intent.kind != "paid" or quote.billing != "member":
        raise ContractError("unsupported")
    if agent is not None:
        actor = await bind_evaluation(db, ctx, job_id, agent=agent)
        effect = await agent.lock_slot(db, actor, intent, quote)
    else:
        actor = await bind_evaluation(db, ctx, job_id)
        effect = await plan_effect(db, actor, intent)
        if effect.state == "planned":
            await reserve(db, effect, quote)
    return await _claim_locked(
        db, actor, effect.effect_id, None, intent.plan, Pins(ctx), None, True
    )


async def finish_evaluation(db: AsyncSession, ctx: OrgContext, job_id: UUID) -> None:
    """Allow draining while stopped. Never release a hold for an ambiguous send."""
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    run = await db.scalar(
        select(SkillEvaluationRun)
        .options(RUN_LIFECYCLE_OPTIONS)
        .where(
            SkillEvaluationRun.id == job_id, private_skill_child_predicate(SkillEvaluationRun, ctx)
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not run or run.user_id != ctx.user_id:
        raise ContractError("denied")
    state = {"completed": "succeeded", "cancelled": "canceled", "failed": "failed"}.get(run.status)
    if not state:
        raise ContractError("stale")
    scope = Scope(ctx.tenant_id, ctx.org_id)
    key = Origin(scope, "skill_evaluation", ctx.user_id, run.skill_id, str(job_id)).key()
    request = await db.scalar(
        select(ExecutionRequest)
        .filter_by(**scope.columns(), accept_key=key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not request:
        raise ContractError("scope_mismatch")
    await retire_evaluation(db, request.request_id, job_id)
    await cancel_plans(db, request.request_id)
    request.state = state
    await db.flush()
