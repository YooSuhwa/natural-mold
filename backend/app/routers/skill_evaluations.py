from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import RES, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.skill_access import SKILL_MIN_VISIBLE, authorize_skill
from app.config import settings
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.error_codes import (
    marketplace_credential_required,
    skill_evaluation_queue_full,
    skill_evaluation_run_not_cancellable,
    skill_evaluation_run_not_found,
    skill_feedback_invalid,
)
from app.exceptions import AppError
from app.marketplace import credential_requirements
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.routers.skill_evaluations_support import (
    load_evaluation_set_or_404,
    record_evaluation_audit,
    require_evaluation_system_llm,
)
from app.schemas.skill_builder import JsonValue
from app.schemas.skill_evaluation import (
    EstimateRequest,
    EstimateResponse,
    EvaluationKind,
    EvaluationModelRole,
    RunRequest,
    RunResponse,
    SkillAgentEvaluationAvailability,
    SkillAgentEvaluationEstimateRequest,
    SkillAgentEvaluationRunCreateRequest,
    SkillEvaluationReason,
    SkillEvaluationRunCancelRequest,
    SkillEvaluationSetCreate,
    SkillEvaluationSetResponse,
    SkillEvaluationTrialDetail,
    SkillEvaluationTrialSummary,
    SkillEvaluationVersionStatsResponse,
)
from app.schemas.skill_feedback import (
    SkillCaseFeedbackResponse,
    SkillCaseFeedbackUpsertRequest,
)
from app.services import skill_evaluation_service, skill_evaluation_views, skill_feedback_service
from app.services.skill_evaluation_worker import (
    SkillEvaluationQueueFull,
    skill_evaluation_worker,
)
from app.skills.intake import agent_plan, paid, policy
from app.skills.intake.evaluation import normalize_cases

router = APIRouter(prefix="/api/skills/{skill_id}/evaluations", tags=["skill-evaluations"])


@router.get("", response_model=list[SkillEvaluationSetResponse])
@authz_policy(RES("skill", "can_view", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def list_skill_evaluations(
    skill_id: uuid.UUID,
    archived: bool = False,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[SkillEvaluationSetResponse]:
    skill = await authorize_skill(db, authz, context, skill_id, "can_view")
    rows = await skill_evaluation_service.list_evaluation_sets(
        db, skill=skill, user_id=user.id, archived=archived
    )
    return await skill_evaluation_views.set_responses(db, context, skill, rows)


@router.post("", response_model=SkillEvaluationSetResponse, status_code=201)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def create_skill_evaluation(
    skill_id: uuid.UUID,
    data: SkillEvaluationSetCreate,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> SkillEvaluationSetResponse:
    skill = await authorize_skill(db, authz, context, skill_id, "can_edit")
    try:
        cases = normalize_cases(data.evals, slug=skill.slug)
        await paid.validate_alternatives(db, context, skill, cases)
    except ValueError as exc:
        raise AppError("invalid_cases", "평가 항목과 대상 스킬을 확인해 주세요.", 422) from exc
    row = await skill_evaluation_service.create_evaluation_set(
        db,
        user_id=user.id,
        skill=skill,
        name=data.name,
        description=data.description,
        evals=cases,
        source_kind="manual",
    )
    await db.commit()
    await db.refresh(row)
    return skill_evaluation_views.new_set_response(row)


@router.get("/version-stats", response_model=list[SkillEvaluationVersionStatsResponse])
@authz_policy(RES("skill", "can_view", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def get_skill_evaluation_version_stats(
    skill_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[SkillEvaluationVersionStatsResponse]:
    skill = await authorize_skill(db, authz, context, skill_id, "can_view")
    stats = await skill_evaluation_service.version_stats(db, skill=skill, user_id=user.id)
    return [
        SkillEvaluationVersionStatsResponse(
            skill_version=item.skill_version,
            content_hash=item.content_hash,
            run_count=item.run_count,
            latest_pass_rate=item.latest_pass_rate,
            avg_pass_rate=item.avg_pass_rate,
            latest_pass_rate_delta=item.latest_pass_rate_delta,
            latest_measured=item.latest_measured,
            comparison_digest=item.comparison_digest,
            first_run_at=item.first_run_at,
            last_run_at=item.last_run_at,
        )
        for item in stats
    ]


@router.get("/agent-availability", response_model=SkillAgentEvaluationAvailability)
@authz_policy(RES("skill", "can_view", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def get_skill_agent_evaluation_availability(
    skill_id: uuid.UUID,
    grader_model_id: EvaluationModelRole = "text_primary",
    runner_model_id: EvaluationModelRole | None = None,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> SkillAgentEvaluationAvailability:
    skill = await authorize_skill(db, authz, context, skill_id, "can_view")
    return await agent_plan.availability(
        db,
        context,
        skill,
        grader_model_id=grader_model_id,
        runner_model_id=runner_model_id,
        authz=authz,
    )


@router.get("/{evaluation_set_id}", response_model=SkillEvaluationSetResponse)
@authz_policy(RES("skill", "can_view", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def get_skill_evaluation(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> SkillEvaluationSetResponse:
    skill = await authorize_skill(db, authz, context, skill_id, "can_view")
    row = await load_evaluation_set_or_404(
        db,
        skill=skill,
        user=user,
        evaluation_set_id=evaluation_set_id,
    )
    return (await skill_evaluation_views.set_responses(db, context, skill, [row]))[0]


@router.post("/{evaluation_set_id}/estimate", response_model=EstimateResponse)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def estimate_skill_evaluation_run(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    data: EstimateRequest = None,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> EstimateResponse:
    skill = await authorize_skill(db, authz, context, skill_id, "can_edit")
    evaluation_set = await load_evaluation_set_or_404(
        db,
        skill=skill,
        user=user,
        evaluation_set_id=evaluation_set_id,
    )
    if isinstance(data, SkillAgentEvaluationEstimateRequest):
        return agent_plan.response(
            await agent_plan.estimate(db, context, skill, evaluation_set, data)
        )
    if data and data.version == 2:
        plan, _ = await paid.estimate(db, context, skill, evaluation_set, paid.options(data))
        return paid.response(plan, len(evaluation_set.evals))
    return await skill_evaluation_service.estimate_run_priced(
        db,
        evaluation_set,
        uses_baseline_comparison=(data.baseline_comparison if data is not None else True),
    )


@router.get("/{evaluation_set_id}/runs", response_model=list[RunResponse])
@authz_policy(RES("skill", "can_view", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def list_skill_evaluation_runs(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    kind: EvaluationKind = "answer",
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[RunResponse]:
    skill = await authorize_skill(db, authz, context, skill_id, "can_view")
    evaluation_set = await load_evaluation_set_or_404(
        db,
        skill=skill,
        user=user,
        evaluation_set_id=evaluation_set_id,
    )
    runs = await skill_evaluation_service.list_runs(
        db,
        skill=skill,
        user_id=user.id,
        evaluation_set=evaluation_set,
        kind=kind,
        context=context,
    )
    return await skill_evaluation_views.run_responses(db, context, runs)


@router.post(
    "/{evaluation_set_id}/runs",
    response_model=RunResponse,
    status_code=201,
)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def create_skill_evaluation_run(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    request: Request,
    data: RunRequest = None,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> RunResponse:
    skill = await authorize_skill(db, authz, context, skill_id, "can_edit")
    evaluation_set = await load_evaluation_set_or_404(
        db,
        skill=skill,
        user=user,
        evaluation_set_id=evaluation_set_id,
    )
    if not settings.skill_evaluation_enabled:
        raise AppError("evaluation_disabled", "현재 스킬 평가 실행이 꺼져 있습니다.", 409)
    config = None
    kind: EvaluationKind = data.kind if data else "answer"
    if data and data.version == 2:
        if isinstance(data, SkillAgentEvaluationRunCreateRequest):
            data.check_case_count(len(evaluation_set.evals))
            await agent_plan.preflight(db, context, skill)
            db.expire(skill)
            skill = await authorize_skill(db, authz, context, skill_id, "can_edit")
        evaluation_set = await load_evaluation_set_or_404(
            db, skill=skill, user=user, evaluation_set_id=evaluation_set_id, for_update=True
        )
        existing = None
        if data.quote_id:
            existing = await db.scalar(
                select(SkillEvaluationRun)
                .filter_by(
                    user_id=user.id,
                    skill_id=skill.id,
                    evaluation_set_id=evaluation_set.id,
                    kind=kind,
                )
                .where(
                    SkillEvaluationRun.run_config["quote"]["quote_id"].as_string() == data.quote_id
                )
            )
        queue_full = existing is None and await skill_evaluation_service.queue_is_full(
            db, context, kind=kind, limit=skill_evaluation_worker.queue_max_size
        )
        if isinstance(data, SkillAgentEvaluationRunCreateRequest):
            config = await agent_plan.consent(
                db, context, skill, evaluation_set, data, existing=existing
            )
        else:
            config = await paid.consent(db, context, skill, evaluation_set, data, existing=existing)
        if existing:
            return await skill_evaluation_views.run_response(db, context, existing)
        if queue_full:
            raise skill_evaluation_queue_full()
    elif (await policy.current(db, context.tenant_id)).mode == "enforce":
        raise AppError("quote_required", "실행 전에 비용과 전송 범위를 확인해 주세요.", 409)
    else:
        missing = await credential_requirements.missing_required_keys(
            db, skill=skill, context=context
        )
        if missing:
            missing_requirement_keys: list[JsonValue] = list(missing)
            await record_evaluation_audit(
                db,
                user=user,
                request=request,
                action="skill_evaluation.credential_missing",
                skill_id=skill.id,
                evaluation_set_id=evaluation_set.id,
                outcome="denied",
                metadata={"missing_requirement_keys": missing_requirement_keys},
            )
            await db.commit()
            raise marketplace_credential_required(
                f"missing required skill credential bindings: {', '.join(missing)}"
            )
        await require_evaluation_system_llm(
            db,
            user=user,
            request=request,
            tenant_id=context.tenant_id,
            skill_id=skill.id,
            evaluation_set_id=evaluation_set.id,
        )
    try:
        skill_evaluation_worker.reserve_slot(kind=kind)
    except SkillEvaluationQueueFull as exc:
        raise skill_evaluation_queue_full() from exc
    reserved_slot = True
    baseline_comparison = data.baseline_comparison if data is not None else True
    try:
        run = await skill_evaluation_service.create_run(
            db,
            user_id=user.id,
            skill=skill,
            evaluation_set=evaluation_set,
            kind=kind,
            run_config=config or (None if baseline_comparison else {"baseline_comparison": False}),
        )
        await record_evaluation_audit(
            db,
            user=user,
            request=request,
            action="skill_evaluation.run_create",
            skill_id=skill.id,
            evaluation_set_id=evaluation_set.id,
            run_id=run.id,
        )
        await db.commit()
        await db.refresh(run)
        if config is not None and skill_evaluation_worker.standby:
            return await skill_evaluation_views.run_response(db, context, run)
        skill_evaluation_worker.enqueue(
            run.id, tenant_id=skill.tenant_id, user_id=user.id, reserved=True, kind=kind
        )
        reserved_slot = False
        return await skill_evaluation_views.run_response(db, context, run)
    finally:
        if reserved_slot:
            skill_evaluation_worker.release_slot(kind=kind)


@router.post(
    "/{evaluation_set_id}/runs/{run_id}/cancel",
    response_model=RunResponse,
)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def cancel_skill_evaluation_run(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    data: SkillEvaluationRunCancelRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> RunResponse:
    skill = await authorize_skill(db, authz, context, skill_id, "can_edit")
    evaluation_set = await load_evaluation_set_or_404(
        db,
        skill=skill,
        user=user,
        evaluation_set_id=evaluation_set_id,
    )
    run = await skill_evaluation_service.get_run(
        db,
        skill=skill,
        user_id=user.id,
        evaluation_set=evaluation_set,
        run_id=run_id,
        context=context,
        for_update=True,
    )
    if run is None:
        raise skill_evaluation_run_not_found()
    try:
        cancelled = await skill_evaluation_service.cancel_run(db, run, reason=data.reason)
    except skill_evaluation_service.SkillEvaluationRunNotCancellable as exc:
        raise skill_evaluation_run_not_cancellable() from exc
    await record_evaluation_audit(
        db,
        user=user,
        request=request,
        action="skill_evaluation.run_cancel",
        skill_id=skill.id,
        evaluation_set_id=evaluation_set.id,
        run_id=cancelled.id,
    )
    kind = cancelled.kind
    await db.commit()
    skill_evaluation_worker.discard(run_id, kind=kind)
    await db.refresh(cancelled)
    return await skill_evaluation_views.run_response(db, context, cancelled)


@router.get(
    "/{evaluation_set_id}/runs/{run_id}/case-feedback",
    response_model=list[SkillCaseFeedbackResponse],
)
@authz_policy(RES("skill", "can_view", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def list_skill_evaluation_case_feedback(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[SkillCaseFeedbackResponse]:
    run = await _load_run_or_404(
        db,
        authz,
        permission="can_view",
        skill_id=skill_id,
        evaluation_set_id=evaluation_set_id,
        run_id=run_id,
        user=user,
        context=context,
    )
    rows = await skill_feedback_service.list_case_feedback(db, run_id=run.id, user_id=user.id)
    return [SkillCaseFeedbackResponse.model_validate(row) for row in rows]


@router.put(
    "/{evaluation_set_id}/runs/{run_id}/case-feedback",
    response_model=SkillCaseFeedbackResponse,
)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def upsert_skill_evaluation_case_feedback(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    data: SkillCaseFeedbackUpsertRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> SkillCaseFeedbackResponse:
    run = await _load_run_or_404(
        db,
        authz,
        permission="can_edit",
        skill_id=skill_id,
        evaluation_set_id=evaluation_set_id,
        run_id=run_id,
        user=user,
        context=context,
    )
    try:
        row = await skill_feedback_service.upsert_case_feedback(
            db,
            run=run,
            user_id=user.id,
            case_index=data.case_index,
            verdict=data.verdict,
            comment=data.comment,
        )
    except skill_feedback_service.SkillFeedbackInvalid as exc:
        raise skill_feedback_invalid(str(exc)) from exc
    await db.commit()
    await db.refresh(row)
    return SkillCaseFeedbackResponse.model_validate(row)


@router.delete(
    "/{evaluation_set_id}/runs/{run_id}/case-feedback/{case_index}",
    status_code=204,
)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def delete_skill_evaluation_case_feedback(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    case_index: int,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> None:
    run = await _load_run_or_404(
        db,
        authz,
        permission="can_edit",
        skill_id=skill_id,
        evaluation_set_id=evaluation_set_id,
        run_id=run_id,
        user=user,
        context=context,
    )
    try:
        skill_feedback_service.check_agent_feedback(run, user.id, case_index)
    except skill_feedback_service.SkillFeedbackInvalid as exc:
        raise skill_feedback_invalid(str(exc)) from exc
    await skill_feedback_service.delete_case_feedback(
        db,
        run_id=run.id,
        user_id=user.id,
        case_index=case_index,
    )
    await db.commit()


async def _load_run_or_404(
    db: AsyncSession,
    authz: AuthzService,
    *,
    permission: str,
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    user: CurrentUser,
    context: OrgContext,
) -> SkillEvaluationRun:
    skill = await authorize_skill(db, authz, context, skill_id, permission)
    evaluation_set = await load_evaluation_set_or_404(
        db,
        skill=skill,
        user=user,
        evaluation_set_id=evaluation_set_id,
    )
    run = await skill_evaluation_service.get_run(
        db,
        skill=skill,
        user_id=user.id,
        evaluation_set=evaluation_set,
        run_id=run_id,
        context=context,
    )
    if run is None:
        raise skill_evaluation_run_not_found()
    return run


@router.get(
    "/{evaluation_set_id}/runs/{run_id}/reasons", response_model=list[SkillEvaluationReason]
)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def list_skill_evaluation_reasons(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[SkillEvaluationReason]:
    run = await _load_run_or_404(
        db,
        authz,
        permission="can_edit",
        skill_id=skill_id,
        evaluation_set_id=evaluation_set_id,
        run_id=run_id,
        user=user,
        context=context,
    )
    return skill_evaluation_views.answer_reasons(run)


@router.get(
    "/{evaluation_set_id}/runs/{run_id}/trials", response_model=list[SkillEvaluationTrialSummary]
)
@authz_policy(RES("skill", "can_view", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def list_skill_evaluation_trials(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[SkillEvaluationTrialSummary]:
    run = await _load_run_or_404(
        db,
        authz,
        permission="can_view",
        skill_id=skill_id,
        evaluation_set_id=evaluation_set_id,
        run_id=run_id,
        user=user,
        context=context,
    )
    return await skill_evaluation_views.trial_summaries(db, context, run)


@router.get(
    "/{evaluation_set_id}/runs/{run_id}/trials/{trial_id}",
    response_model=SkillEvaluationTrialDetail,
)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def get_skill_evaluation_trial(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    run_id: uuid.UUID,
    trial_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> SkillEvaluationTrialDetail:
    run = await _load_run_or_404(
        db,
        authz,
        permission="can_edit",
        skill_id=skill_id,
        evaluation_set_id=evaluation_set_id,
        run_id=run_id,
        user=user,
        context=context,
    )
    return await skill_evaluation_views.trial_detail(db, context, run, trial_id)


async def _editable_set(db, skill, ctx, key, version):
    row = await db.scalar(
        select(SkillEvaluationSet)
        .filter_by(id=key, user_id=ctx.user_id, skill_id=skill.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not row:
        raise AppError("not_found", "평가 세트를 찾을 수 없습니다.", 404)
    if version != f'"{row.id}"' or (row.generation_strategy or {}).get("hidden"):
        successors = await skill_evaluation_views.visible_successors(db, [row])
        details = {"latest": successors[row.id]}
        if not version:
            raise AppError(
                "version_required", "저장할 평가 세트의 버전을 확인해 주세요.", 428, details
            )
        raise AppError(
            "stale_version",
            "평가 세트가 바뀌었어요. 최신 버전을 확인해 주세요.",
            412,
            details,
        )
    return row


@router.put("/{evaluation_set_id}", response_model=SkillEvaluationSetResponse, status_code=201)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def edit_set(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    data: SkillEvaluationSetCreate,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    if_match: str | None = Header(None),
    _csrf: None = Depends(verify_csrf),
):
    skill = await authorize_skill(db, authz, context, skill_id, "can_edit")
    old = await _editable_set(db, skill, context, evaluation_set_id, if_match)
    try:
        cases = normalize_cases(data.evals, slug=skill.slug)
        await paid.validate_alternatives(db, context, skill, cases)
    except ValueError as exc:
        raise AppError("invalid_cases", "평가 항목을 확인해 주세요.", 422) from exc
    new = await skill_evaluation_service.create_evaluation_set(
        db,
        user_id=context.user_id,
        skill=skill,
        name=data.name,
        description=data.description,
        evals=cases,
        source_kind="manual",
        generation_strategy={"previous": str(old.id)},
    )
    old.generation_strategy = {
        **(old.generation_strategy or {}),
        "hidden": True,
        "successor": str(new.id),
    }
    await db.commit()
    return skill_evaluation_views.new_set_response(new)


@router.delete("/{evaluation_set_id}", status_code=204)
@authz_policy(RES("skill", "can_edit", param="skill_id", min_visible=SKILL_MIN_VISIBLE))
async def hide_set(
    skill_id: uuid.UUID,
    evaluation_set_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    if_match: str | None = Header(None),
    _csrf: None = Depends(verify_csrf),
) -> Response:
    skill = await authorize_skill(db, authz, context, skill_id, "can_edit")
    row = await _editable_set(db, skill, context, evaluation_set_id, if_match)
    row.generation_strategy = {**(row.generation_strategy or {}), "hidden": True}
    await db.commit()
    return Response(status_code=204)
