from __future__ import annotations

from anyio.to_thread import run_sync
from sqlalchemy.ext.asyncio import AsyncSession

from app import feature_settings
from app.agent_runtime import evaluation_sandbox_policy, skill_sandbox
from app.agent_runtime.runtime_policy import ToolApprovalToolV1
from app.agent_runtime.skill_execution_policy import timeout_error
from app.authz import runtime
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.service import AuthzService
from app.authz.service_types import Verdict
from app.authz.skill_access import SKILL_MIN_VISIBLE
from app.config import settings
from app.exceptions import AppError
from app.execution_digest import digest
from app.guardrails.policy import GuardrailPolicyError, tool_risk_from_settings
from app.models.organization import Tenant
from app.models.skill import Skill
from app.schemas.skill_evaluation import EvaluationModelRole, SkillAgentEvaluationAvailability
from app.services.company_execution_settings import company_runtime_settings
from app.skills.runtime_dict import to_runtime_dict
from app.tools.keys import ref_of, skill_ref

from . import agent_inputs, agent_materials, agent_policy, evaluation_routes, policy, rule_grader
from .evidence import held


def _approval_required() -> AppError:
    return AppError(
        "approval_required", "추가 승인이 필요한 명령은 실제 실행 평가에서 사용할 수 없어요.", 409
    )


async def _tool_policy(db: AsyncSession, tenant: Tenant, skill: Skill) -> str:
    runtime_settings = company_runtime_settings(tenant)
    if (
        settings.skill_policy_mode != "enforce"
        or not settings.skill_internal_auto
        or runtime_settings.skill_approvals != "verified"
        or runtime_settings.artifact_write == "disabled"
    ):
        raise _approval_required()
    if skill.approval_default:
        approval = ToolApprovalToolV1.model_validate(skill.approval_default)
        if approval.mode == "always":
            raise _approval_required()
    refs = [
        (skill_ref(to_runtime_dict(skill)), "code_execution"),
        (ref_of("execute_in_skill"), "code_execution"),
        *((ref_of(name), "write_internal") for name in ("write_file", "edit_file")),
        *((ref_of(name), "read_only") for name in ("ls", "read_file", "glob", "grep")),
    ]
    saved = (tenant.settings or {}).get("guardrails") or {}
    if not isinstance(saved, dict):
        raise _approval_required()
    levels = saved.get("tool_risk") or {}
    if not isinstance(levels, dict):
        raise _approval_required()
    company = await tool_risk_from_settings(
        db, tenant.id, tenant.settings, resource_key=tuple(ref.key for ref, _ in refs)
    )
    for ref, level in refs:
        if levels.get(level) in ("approval", "block") or (
            company
            and (company.blocks(ref, level) or company.always_asks(ref) or company.tool_asks(ref))
        ):
            raise _approval_required()
    return digest(
        [
            skill.approval_default,
            runtime_settings.model_dump(mode="json"),
            saved,
            {key: value.to_json() for key, value in company.tools.items()} if company else {},
        ]
    )


async def policy_pins(db: AsyncSession, ctx: OrgContext, skill: Skill) -> dict:
    if skill.is_system or (skill.user_id, skill.org_id, skill.tenant_id) != (
        ctx.user_id,
        ctx.org_id,
        ctx.tenant_id,
    ):
        raise AppError("permission_required", "소유한 스킬만 실제 실행으로 평가할 수 있어요.", 403)
    rules = await policy.current(db, ctx.tenant_id)
    stored = await feature_settings.load_stored(db, ctx)
    if (
        not rules.can_evaluate(ctx.tenant_id, ctx.org_id)
        or feature_settings.decide(feature_settings.CHAT_EXECUTION_CONTRACT, stored).value
        is not True
        or any(
            layer.get("skill_evaluation_enabled") is False
            for layer in (stored.company, stored.organization, stored.user)
        )
    ):
        raise AppError("evaluation_disabled", "현재 스킬 평가가 꺼져 있어요.", 409)
    revision = await agent_policy.require_enabled(db, ctx)
    if any(
        layer.get("skill_agent_evaluation") is False
        for layer in (stored.company, stored.organization, stored.user)
    ):
        raise AppError("agent_evaluation_disabled", "현재 실제 실행 평가가 꺼져 있어요.", 409)
    if rules.scripts == "block":
        raise held()
    try:
        tenant = await db.get_one(Tenant, ctx.tenant_id, populate_existing=True)
        tools = await _tool_policy(db, tenant, skill)
    except (GuardrailPolicyError, ValueError, TypeError, AttributeError):
        raise _approval_required() from None
    if skill.execution_profile is not None and not isinstance(skill.execution_profile, dict):
        raise held()
    timeout = (skill.execution_profile or {}).get("timeout_seconds")
    if timeout is not None and timeout_error(timeout):
        raise AppError("unsupported_skill", "스킬의 명령 실행 제한 시간을 확인해 주세요.", 409)
    return {
        "policy_revision": revision,
        "intake_version": rules.version,
        "policy_hash": digest([tools, rules.model_dump(mode="json")]),
    }


def sandbox_pin() -> str:
    if not evaluation_sandbox_policy.evaluation_sandbox_enabled():
        raise _unavailable("sandbox_unavailable")
    return digest(
        [
            settings.skill_sandbox_image,
            settings.skill_sandbox_domain,
            settings.skill_sandbox_use_server_proxy,
            settings.skill_sandbox_cpu,
            settings.skill_sandbox_memory,
        ]
    )


def _unavailable(code: str) -> AppError:
    messages = {
        "sandbox_unavailable": "관리자에게 격리 환경과 네트워크 차단 정책 확인을 요청해 주세요.",
        "unsupported_skill": "이 스킬에 필요한 Python 또는 Node 실행 환경을 확인해 주세요.",
        "grader_unavailable": "관리자에게 규칙 채점기와 격리 환경 확인을 요청해 주세요.",
        "no_script": "실행할 스크립트가 없어요. 답변 평가를 이용해 주세요.",
    }
    return AppError(code, messages[code], 409)


async def probe(db: AsyncSession, scripts: tuple[str, ...], *, run_grader: bool) -> None:
    await db.commit()
    reason = await skill_sandbox.evaluation_sandbox_reason(scripts)
    if reason is not None:
        raise _unavailable(reason)
    ready = (
        await rule_grader.grader_available()
        if run_grader
        else await run_sync(rule_grader.grader_configured)
    )
    if not ready:
        raise _unavailable("grader_unavailable")


async def preflight(db: AsyncSession, ctx: OrgContext, skill: Skill) -> None:
    await policy_pins(db, ctx, skill)
    scripts = await agent_materials.inspect_materials(db, ctx, skill)
    sandbox_pin()
    await probe(db, scripts, run_grader=True)


async def availability(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    *,
    grader_model_id: EvaluationModelRole,
    runner_model_id: EvaluationModelRole | None = None,
    authz: AuthzService | None = None,
) -> SkillAgentEvaluationAvailability:
    reason = None
    try:
        await policy_pins(db, ctx, skill)
        service = authz or runtime.runtime_authz()
        await service.require(
            Principal.for_user(ctx),
            "can_edit",
            f"skill:{skill.id}",
            min_visible=SKILL_MIN_VISIBLE,
            resource_org_id=skill.org_id,
            legacy=Verdict.ALLOW,
        )
        scripts = await agent_materials.inspect_materials(db, ctx, skill)
        sandbox_pin()
        routes = await evaluation_routes.resolve_slot_routes(
            db,
            ctx,
            grader_model_id=grader_model_id,
            runner_model_id=runner_model_id,
            has_grades=False,
            availability=True,
        )
        agent_inputs.check(skill, routes)
        await probe(db, scripts, run_grader=False)
    except AppError as error:
        reason = error.code
    return SkillAgentEvaluationAvailability(
        available=reason is None,
        reason_code=reason,
        grader_model_id=grader_model_id,
        runner_model_id=runner_model_id if runner_model_id != grader_model_id else None,
    )
