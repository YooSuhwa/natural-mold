"""Company guardrail policy and templates (guardrail-minimum-plan.md §3.4).

``/api/tenants/{tenant_id}/guardrails``: company members read, ``can_manage_tenant``
writes; the policy shares the tenant ``updated_at`` ``If-Match`` with the other company
policies, and template writes check the template's own ``updated_at``. Templates are drafts
until published; a published version never changes.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import GOVERNANCE, SELF, authz_policy
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.exceptions import AppError
from app.routers.conversation_gate_http import (
    BoundedConversationJsonRoute,
    ConversationErrorResponse,
)
from app.routers.tenant_policies import company_context
from app.schemas.conversation_gate import ConversationGateSettingsOut, ConversationGateUpdate
from app.schemas.conversation_gate_preview import ConversationGatePreview
from app.schemas.guardrails import (
    GuardrailPolicyOut,
    GuardrailPolicyUpdate,
    GuardrailTemplateCreate,
    GuardrailTemplateOut,
    GuardrailTemplateRevert,
    GuardrailTemplateUpdate,
    GuardrailTemplateVersionOut,
    RegistrationSettingsOut,
    RegistrationSettingsUpdate,
    ToolPolicyImpactOut,
    ToolPolicyListOut,
    ToolPolicySaved,
    ToolPolicyTarget,
    ToolPolicyUpdate,
    ToolTierOut,
    ToolTierUpdate,
)
from app.services import (
    audit_service,
    conversation_gate_admin,
    conversation_gate_preview,
    guardrails_admin,
    registration_admin,
    skill_agent_policy_admin,
    tool_policies_admin,
    tool_tiers_admin,
)
from app.services.tenants.versioning import bump_timestamp, etag, parse_version, utc_timestamp
from app.skills.intake import agent_policy
from app.skills.intake.policy import ExceptionRule, PolicyView
from app.skills.intake.policy import Policy as IntakePolicy
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)

router = APIRouter(
    prefix="/api/tenants/{tenant_id}/guardrails",
    tags=["company administration"],
    route_class=BoundedConversationJsonRoute,
)


def _mutation(
    db: AsyncSession, request: Request, user: CurrentUser, if_match: str | None = None
) -> guardrails_admin.CompanyMutation:
    return guardrails_admin.CompanyMutation(db, request, user, if_match)


@router.get("", response_model=GuardrailPolicyOut)
@authz_policy(SELF)
async def get_guardrail_policy(
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> JSONResponse:
    result = await guardrails_admin.policy_view(db, context.tenant)
    return JSONResponse(
        content=result.model_dump(mode="json"), headers={"ETag": etag(result.updated_at)}
    )


@router.put("", response_model=GuardrailPolicyOut)
@authz_policy(GOVERNANCE)
async def put_guardrail_policy(
    payload: GuardrailPolicyUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> JSONResponse:
    result = await guardrails_admin.update_policy(
        _mutation(db, request, user, if_match), context, payload
    )
    return JSONResponse(
        content=result.model_dump(mode="json"), headers={"ETag": etag(result.updated_at)}
    )


@router.get("/conversation-gate", response_model=ConversationGateSettingsOut)
@authz_policy(SELF)
async def get_conversation_gate_settings(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> ConversationGateSettingsOut:
    result = await conversation_gate_admin.view(db, context.tenant.id)
    response.headers["ETag"] = etag(result.updated_at)
    response.headers["Cache-Control"] = "private, no-store"
    return result


@router.put(
    "/conversation-gate",
    response_model=ConversationGateSettingsOut,
    responses={
        409: {
            "model": ConversationErrorResponse,
            "description": "Company settings version changed",
        },
        413: {"model": ConversationErrorResponse, "description": "Request exceeds the size limit"},
        422: {"model": ConversationErrorResponse, "description": "Invalid policy fields"},
        503: {
            "model": ConversationErrorResponse,
            "description": "Policy is temporarily unavailable",
        },
    },
)
@authz_policy(GOVERNANCE)
async def put_conversation_gate_settings(
    payload: ConversationGateUpdate,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> ConversationGateSettingsOut:
    result = await conversation_gate_admin.update(db, context, payload, if_match)
    response.headers["ETag"] = etag(result.updated_at)
    response.headers["Cache-Control"] = "private, no-store"
    return result


@router.post(
    "/conversation-gate/preview",
    response_model=ConversationGatePreview,
    responses={
        413: {"model": ConversationErrorResponse, "description": "Request exceeds the size limit"},
        422: {"model": ConversationErrorResponse, "description": "Invalid policy fields"},
        503: {"model": ConversationErrorResponse, "description": "Policy is unavailable"},
    },
)
@authz_policy(GOVERNANCE)
async def preview_conversation_gate_settings(
    payload: ConversationGateUpdate,
    db: AsyncSession = Depends(get_db),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
) -> ConversationGatePreview:
    return await conversation_gate_preview.preview(db, context, payload)


@router.get("/templates", response_model=list[GuardrailTemplateOut])
@authz_policy(SELF)
async def list_guardrail_templates(
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> list[GuardrailTemplateOut]:
    return await guardrails_admin.list_templates(db, context.tenant.id)


@router.post("/templates", response_model=GuardrailTemplateOut, status_code=201)
@authz_policy(GOVERNANCE)
async def create_guardrail_template(
    payload: GuardrailTemplateCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
) -> GuardrailTemplateOut:
    return await guardrails_admin.create_template(_mutation(db, request, user), context, payload)


@router.patch("/templates/{template_id}", response_model=GuardrailTemplateOut)
@authz_policy(GOVERNANCE)
async def update_guardrail_template(
    template_id: UUID,
    payload: GuardrailTemplateUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> GuardrailTemplateOut:
    return await guardrails_admin.update_template(
        _mutation(db, request, user, if_match), context, template_id, payload
    )


@router.post("/templates/{template_id}/publish", response_model=GuardrailTemplateOut)
@authz_policy(GOVERNANCE)
async def publish_guardrail_template(
    template_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> GuardrailTemplateOut:
    return await guardrails_admin.publish_template(
        _mutation(db, request, user, if_match), context, template_id
    )


@router.post("/templates/{template_id}/archive", response_model=GuardrailTemplateOut)
@authz_policy(GOVERNANCE)
async def archive_guardrail_template(
    template_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> GuardrailTemplateOut:
    return await guardrails_admin.archive_template(
        _mutation(db, request, user, if_match), context, template_id
    )


@router.get("/templates/{template_id}/versions", response_model=list[GuardrailTemplateVersionOut])
@authz_policy(SELF)
async def list_guardrail_template_versions(
    template_id: UUID,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> list[GuardrailTemplateVersionOut]:
    return await guardrails_admin.list_versions(db, context.tenant.id, template_id)


@router.post("/templates/{template_id}/revert", response_model=GuardrailTemplateOut)
@authz_policy(GOVERNANCE)
async def revert_guardrail_template(
    template_id: UUID,
    payload: GuardrailTemplateRevert,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> GuardrailTemplateOut:
    return await guardrails_admin.revert_template(
        _mutation(db, request, user, if_match), context, template_id, payload
    )


@router.get("/tool-policies", response_model=ToolPolicyListOut)
@authz_policy(SELF)
async def list_tool_policies(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> ToolPolicyListOut:
    response.headers["ETag"] = etag(context.tenant.updated_at)
    return ToolPolicyListOut(
        policies=await tool_policies_admin.list_policies(db, context.tenant.id)
    )


@router.get("/tool-policies/targets", response_model=list[ToolPolicyTarget])
@authz_policy(GOVERNANCE)
async def list_tool_policy_targets(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> list[ToolPolicyTarget]:
    response.headers["ETag"] = etag(context.tenant.updated_at)
    return await tool_policies_admin.targets(db, context)


@router.put("/tool-policies/{resource_key}", response_model=ToolPolicySaved)
@authz_policy(GOVERNANCE)
async def put_tool_policy(
    resource_key: str,
    payload: ToolPolicyUpdate,
    request: Request,
    if_match: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
) -> ToolPolicySaved:
    return await tool_policies_admin.save(
        _mutation(db, request, user, if_match), context, resource_key, payload
    )


@router.put("/tool-tiers/{resource_key}", response_model=ToolTierOut)
@authz_policy(GOVERNANCE)
async def put_tool_tier(
    resource_key: str,
    payload: ToolTierUpdate,
    request: Request,
    response: Response,
    if_match: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
) -> ToolTierOut:
    result, version = await tool_tiers_admin.for_company(
        _mutation(db, request, user, if_match), context, resource_key, payload
    )
    response.headers["ETag"] = version
    return result


@router.post("/tool-policies/{resource_key}/impact", response_model=ToolPolicyImpactOut)
@authz_policy(GOVERNANCE)
async def preview_tool_policy_impact(
    resource_key: str,
    payload: ToolPolicyUpdate,
    db: AsyncSession = Depends(get_db),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
) -> ToolPolicyImpactOut:
    return await tool_policies_admin.impact(db, context, resource_key, payload)


@router.get("/registration", response_model=RegistrationSettingsOut)
@authz_policy(SELF)
async def get_registration_settings(
    context: TenantAdminContext = Depends(company_context),
) -> JSONResponse:
    result = registration_admin.view(context.tenant)
    return JSONResponse(
        content=result.model_dump(mode="json"), headers={"ETag": etag(result.updated_at)}
    )


@router.put("/registration", response_model=RegistrationSettingsOut)
@authz_policy(GOVERNANCE)
async def put_registration_settings(
    payload: RegistrationSettingsUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> JSONResponse:
    result = await registration_admin.update(
        _mutation(db, request, user, if_match), context, payload
    )
    return JSONResponse(
        content=result.model_dump(mode="json"), headers={"ETag": etag(result.updated_at)}
    )


class SkillAgentPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


@router.get("/skill-agent-evaluation", response_model=agent_policy.AgentPolicy)
@authz_policy(SELF)
async def get_skill_agent_evaluation_policy(
    response: Response,
    context: TenantAdminContext = Depends(company_context),
) -> agent_policy.AgentPolicy:
    response.headers["ETag"] = etag(context.tenant.updated_at)
    response.headers["Cache-Control"] = "private, no-store"
    return agent_policy.read(context.tenant.settings)


@router.put("/skill-agent-evaluation", response_model=agent_policy.AgentPolicy)
@authz_policy(GOVERNANCE)
async def update_skill_agent_evaluation_policy(
    payload: SkillAgentPolicyUpdate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> agent_policy.AgentPolicy:
    result, updated_at = await skill_agent_policy_admin.update(
        _mutation(db, request, user, if_match), context, payload.enabled
    )
    response.headers["ETag"] = etag(updated_at)
    response.headers["Cache-Control"] = "private, no-store"
    return result


class IntakeState(BaseModel):
    id: UUID
    state: str


class FailedIntake(BaseModel):
    id: UUID
    source: str
    created_at: datetime


class IntakeOperations(BaseModel):
    total: int
    holds: int
    failures: int
    held: list[IntakeState]
    failed: list[FailedIntake]


def _intake_view(context):
    try:
        rules = IntakePolicy.model_validate((context.tenant.settings or {}).get("skill_intake", {}))
        content = rules.model_dump(mode="json", exclude={"exceptions"})
    except ValueError:
        content = {
            **IntakePolicy(
                mode="off", evaluation_enabled=False, stopped=True, execution_stopped=True
            ).model_dump(mode="json", exclude={"exceptions"}),
            "invalid": True,
        }
    return JSONResponse(
        content=PolicyView.model_validate(content).model_dump(mode="json", exclude_unset=True),
        headers={"ETag": etag(context.tenant.updated_at)},
    )


@router.get("/skill-intake", response_model=PolicyView)
@authz_policy(SELF)
async def get_intake_policy(context: TenantAdminContext = Depends(company_context)):
    return _intake_view(context)


async def _intake_admin(db, context, match=None, *, read=False, repair: IntakePolicy | None = None):
    fresh = await load_tenant_admin_context(
        db, context.actor, TenantAdminTarget(context.tenant.id, permission="can_manage_tenant")
    )
    if not read:
        if not match:
            raise AppError("version_required", "최신 설정을 먼저 불러와 주세요.", 428)
        if parse_version(match, quoted=True) != utc_timestamp(fresh.tenant.updated_at):
            raise AppError("stale_version", "설정이 바뀌었습니다. 다시 확인해 주세요.", 412)
    try:
        return fresh, IntakePolicy.model_validate(
            (fresh.tenant.settings or {}).get("skill_intake", {})
        )
    except ValueError:
        if repair is None:
            raise AppError("invalid_policy", "반입 정책을 먼저 복구해 주세요.", 409) from None
        if "mode" not in repair.model_fields_set:
            repair.mode = "off"
        if not (repair.stopped and repair.execution_stopped and repair.mode == "off"):
            raise AppError(
                "invalid_policy", "검사와 실행을 중지한 상태로 먼저 복구해 주세요.", 409
            ) from None
        return fresh, IntakePolicy(mode="off", evaluation_enabled=False)


async def _save_intake(db, fresh, rules):
    tenant = fresh.tenant
    rules.version += 1
    tenant.settings = {**(tenant.settings or {}), "skill_intake": rules.model_dump(mode="json")}
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=fresh.actor.id,
        action="skill_intake.policy_changed",
        target_type="tenant",
        target_id=tenant.id,
        tenant_id=tenant.id,
        outcome="success",
        metadata={"version": rules.version, "mode": rules.mode},
    )
    await db.commit()
    await db.refresh(tenant)


@router.put("/skill-intake", response_model=PolicyView)
@authz_policy(GOVERNANCE)
async def update_intake_policy(
    payload: IntakePolicy,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
    _csrf: None = Depends(verify_csrf),
):
    fresh, rules = await _intake_admin(db, context, if_match, repair=payload)
    changes = payload.model_fields_set - {"version", "exceptions"}
    merged = rules.model_copy(update={key: getattr(payload, key) for key in changes})
    await _save_intake(db, fresh, merged)
    return _intake_view(fresh)


@router.get("/skill-intake/exceptions", response_model=list[ExceptionRule])
@authz_policy(GOVERNANCE)
async def list_intake_exceptions(
    db: AsyncSession = Depends(get_db), context: TenantAdminContext = Depends(company_context)
):
    fresh, rules = await _intake_admin(db, context, read=True)
    return JSONResponse(
        content=rules.model_dump(mode="json")["exceptions"],
        headers={"ETag": etag(fresh.tenant.updated_at)},
    )


@router.post("/skill-intake/exceptions", status_code=201, response_model=ExceptionRule)
@authz_policy(GOVERNANCE)
async def add_intake_exception(
    payload: ExceptionRule,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
    _csrf: None = Depends(verify_csrf),
):
    from app.config import settings
    from app.skills.intake.evidence import now
    from app.skills.intake.policy import require_company_org

    fresh, rules = await _intake_admin(db, context, if_match)
    await require_company_org(db, fresh.tenant.id, payload.org_id)
    from app.skills.staging import check_text

    check_text(payload.reason)
    if (
        settings.personal_docker
        or len(rules.exceptions) >= 200
        or payload.expires_at <= now()
        or payload.rule in {"TT3", "YR1", "YR2", "SECRET", *rules.always_block_rules}
        or any(r.id == payload.id for r in rules.exceptions)
    ):
        raise AppError("invalid_exception", "이 규칙에 예외를 추가할 수 없습니다.", 422)
    rules.exceptions.append(payload)
    await _save_intake(db, fresh, rules)
    return payload


@router.delete("/skill-intake/exceptions/{exception_id}", status_code=204)
@authz_policy(GOVERNANCE)
async def delete_intake_exception(
    exception_id: UUID,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
    _csrf: None = Depends(verify_csrf),
) -> Response:
    fresh, rules = await _intake_admin(db, context, if_match)
    rules.exceptions = [r for r in rules.exceptions if r.id != exception_id]
    await _save_intake(db, fresh, rules)
    return Response(status_code=204)


@router.get("/skill-intake/operations", response_model=IntakeOperations)
@authz_policy(GOVERNANCE)
async def intake_operations(
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
):
    from app.skills.intake.requests import operations

    if context.tenant.id != ctx.tenant_id:
        raise AppError("not_found", "회사를 찾을 수 없습니다.", 404)
    await _intake_admin(db, context, read=True)
    return await operations(db, ctx)


@router.post(
    "/skill-intake/operations/{intake_id}/retry", status_code=202, response_model=IntakeState
)
@authz_policy(GOVERNANCE)
async def retry_intake_failure(
    intake_id: UUID,
    key: str = Header(alias="Idempotency-Key", min_length=1, max_length=200),
    ctx: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
    _csrf: None = Depends(verify_csrf),
):
    from app.skills.intake.requests import admin_retry

    if context.tenant.id != ctx.tenant_id:
        raise AppError("not_found", "회사를 찾을 수 없습니다.", 404)
    await _intake_admin(db, context, read=True)
    return await admin_retry(db, ctx, key, intake_id)
