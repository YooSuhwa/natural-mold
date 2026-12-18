"""Company policy defaults apply to unconfigured agents, limits also to existing agents."""

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import (
    JsonValue,
    ResolvedRuntimePolicy,
    RuntimePolicyV1,
    resolve_runtime_policy,
    runtime_policy_to_json,
)
from app.exceptions import ValidationError
from app.models.conversation import Conversation
from app.models.organization import Tenant
from app.schemas.company_execution import CompanyExecutionSettings, CompanyRuntimeSettings
from app.tenancy.limit_usage import company_timezone

RUNTIME_KEY = "runtime_capabilities"


def company_runtime_settings(tenant: Tenant) -> CompanyRuntimeSettings:
    return CompanyRuntimeSettings.model_validate((tenant.settings or {}).get(RUNTIME_KEY, {}))


def execution_settings(tenant: Tenant) -> CompanyExecutionSettings:
    settings = tenant.settings or {}
    schedules = settings.get("schedules")
    limit = schedules.get("max_per_user") if isinstance(schedules, dict) else None
    return CompanyExecutionSettings.model_validate(
        {
            "timezone": company_timezone(settings).key,
            "schedules_max_per_user": limit if type(limit) is int and limit > 0 else None,
            "registration_policy": settings.get("registration_policy"),
            "runtime": company_runtime_settings(tenant),
        }
    )


def store_execution_settings(tenant: Tenant, values: CompanyExecutionSettings) -> None:
    settings = dict(tenant.settings or {})
    schedules = settings.get("schedules")
    settings["schedules"] = {
        **(schedules if isinstance(schedules, dict) else {}),
        "max_per_user": values.schedules_max_per_user,
    }
    settings["timezone"] = values.timezone
    settings["registration_policy"] = values.registration_policy
    if values.runtime.skill_approvals != company_runtime_settings(tenant).skill_approvals:
        if values.runtime.skill_approvals == "verified":
            settings["skill_verified_since"] = datetime.now(UTC).isoformat()
        else:
            settings.pop("skill_verified_since", None)
    settings[RUNTIME_KEY] = values.runtime.model_dump(mode="json")
    tenant.settings = settings


def skill_mode(tenant: Tenant, conversation: Conversation) -> str:
    from app.authz.execution_access import utc
    from app.config import settings

    if (
        conversation.source != "ui"
        or conversation.side_chat_parent_id
        or conversation.tenant_id != tenant.id
    ):
        return "legacy"
    if settings.skill_policy_mode != "enforce":
        return settings.skill_policy_mode
    since = (tenant.settings or {}).get("skill_verified_since")
    if company_runtime_settings(tenant).skill_approvals != "verified":
        return "legacy"
    if "skill_verified_since" not in (tenant.settings or {}):
        return "enforce"
    if isinstance(since, str):
        try:
            if utc(conversation.created_at) >= utc(datetime.fromisoformat(since)):
                return "enforce"
        except ValueError:
            pass
    return "legacy"


def company_resolved_policy(
    stored: Mapping[str, JsonValue] | None, limits: CompanyRuntimeSettings
) -> ResolvedRuntimePolicy:
    base = resolve_runtime_policy(stored)
    original = runtime_policy_to_json(base.effective)
    policy = original.copy()
    if limits.artifact_write == "disabled" or (
        stored is None and limits.artifact_write == "opt_in"
    ):
        policy["filesystem"] = {"mode": "inspect"}
    if limits.todo == "disabled" or (stored is None and limits.todo == "opt_in"):
        policy["todo"] = {"enabled": False}
    if policy == original:
        return base
    return resolve_runtime_policy(policy)


async def validate_agent_capabilities(
    db: AsyncSession, tenant_id: UUID, requested: RuntimePolicyV1 | None
) -> None:
    if requested is None:
        return
    tenant = await db.get_one(Tenant, tenant_id)
    requested_json = runtime_policy_to_json(requested)
    effective = company_resolved_policy(requested_json, company_runtime_settings(tenant))
    if requested_json != runtime_policy_to_json(effective.effective):
        raise ValidationError(
            "RUNTIME_POLICY_COMPANY_LIMIT", "회사에서 허용한 실행 기능을 초과했습니다."
        )
