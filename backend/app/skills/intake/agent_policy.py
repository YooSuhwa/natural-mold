from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.organization import Organization, Tenant

SETTING = "skill_agent_evaluation"


@dataclass(frozen=True, slots=True)
class AgentPolicy:
    enabled: bool
    revision: int
    invalid: bool = False


def read(settings: object) -> AgentPolicy:
    if not isinstance(settings, dict):
        return AgentPolicy(False, 0, invalid=True)
    if SETTING not in settings:
        return AgentPolicy(True, 0)
    value = settings[SETTING]
    if not isinstance(value, dict):
        return AgentPolicy(False, 0, invalid=True)
    revision = value.get("revision")
    if type(revision) is not int or revision < 0:
        return AgentPolicy(False, 0, invalid=True)
    enabled = value.get("enabled")
    if type(enabled) is not bool or value.keys() != {"enabled", "revision"}:
        return AgentPolicy(False, revision, invalid=True)
    return AgentPolicy(enabled, revision)


async def require_enabled(db: AsyncSession, ctx: OrgContext) -> int:
    settings = await db.scalar(
        select(Tenant.settings)
        .join(Organization, Organization.tenant_id == Tenant.id)
        .where(
            Tenant.id == ctx.tenant_id,
            Tenant.status == "active",
            Organization.id == ctx.org_id,
            Organization.status == "active",
        )
    )
    current = read(settings)
    if not current.enabled:
        raise AppError(
            "agent_evaluation_disabled",
            "회사에서 실제 실행 평가를 사용할 수 없어요. 관리자에게 설정 확인을 요청해 주세요.",
            409,
        )
    return current.revision
