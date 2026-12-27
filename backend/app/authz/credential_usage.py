"""Who still uses a credential: whoever left or lost access cannot disconnect and never counts."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import denials
from app.authz.client import AuthzUnavailable
from app.authz.org_administrators import active_org_user_ids
from app.authz.principal import Principal
from app.authz.service_core import AuthzDecisions
from app.config import settings
from app.credentials.company_use import designated_to, is_company_credential
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.mcp_server import McpServer
from app.models.organization import OrganizationMember
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.skill import Skill
from app.models.tool import Tool


@dataclass(frozen=True, slots=True)
class CredentialUse:
    user_id: UUID | None
    org_id: UUID | None
    resource_type: str
    resource_id: UUID
    is_default: bool = True
    name: str | None = None

    def detail(self, name: str | None = None) -> dict[str, object]:
        return {
            "resource_type": self.resource_type,
            "resource_id": str(self.resource_id),
            "is_default": self.is_default,
            **({"resource_name": label} if (label := name or self.name) else {}),
        }


class CredentialInUse(AppError):
    def __init__(self, uses: list[CredentialUse], other_member_count: int) -> None:
        self.uses = uses
        super().__init__(
            "credential_in_use",
            "이 자격 증명을 사용하는 도구의 연결을 먼저 해제해 주세요."
            if uses
            else f"다른 구성원 {other_member_count}명이 사용 중인 자격 증명입니다. "
            "사용 권한이나 연결을 해제한 뒤 다시 시도해 주세요.",
            status=409,
            details={
                "resources": [use.detail() for use in uses],
                "other_member_count": other_member_count,
            },
        )


async def _uses(db: AsyncSession, credential_id: UUID) -> list[CredentialUse]:
    skills = await db.execute(
        select(SkillCredentialBinding.user_id, Skill.org_id, Skill.id)
        .join(Skill, Skill.id == SkillCredentialBinding.skill_id)
        .where(SkillCredentialBinding.credential_id == credential_id)
    )
    found = [CredentialUse(user, org, "skill", key) for user, org, key in skills]
    if not settings.connection_profiles_enabled:
        return found
    bindings = await db.scalars(select(Binding).where(Binding.credential_id == credential_id))
    found += [
        CredentialUse(row.user_id, row.org_id, row.resource_type, row.resource_id, row.is_default)
        for row in bindings
    ]
    for kind, model in (("tool", Tool), ("mcp_server", McpServer)):
        attached = await db.execute(
            select(model.user_id, model.org_id, model.id, model.name).where(
                model.credential_id == credential_id
            )
        )
        found += [
            CredentialUse(user, org, kind, key, name=name) for user, org, key, name in attached
        ]
    return found


async def _able(
    db: AsyncSession,
    credential: Credential,
    authz: AuthzDecisions,
    holders: Mapping[UUID, set[UUID]],
) -> set[UUID]:
    """Active members, by organization, who own the credential or may use it now."""
    tenant_id = credential.tenant_id
    if tenant_id is None:
        return set()
    company = is_company_credential(credential, tenant_id)
    enforced = authz.enforces("credential")
    able: set[UUID] = set()
    for org_id, users in holders.items():
        reached = org_id == credential.org_id
        if company:
            reached = enforced or await designated_to(db, credential, org_id)
        if not reached:
            continue
        members = set(
            await db.scalars(
                active_org_user_ids(org_id, tenant_id).where(OrganizationMember.user_id.in_(users))
            )
        )
        if not enforced:
            able |= members if company else members & {credential.user_id}
            continue
        able |= members & {credential.user_id}
        others = [Principal("user", user, org_id) for user in members - able]
        try:
            allowed = await authz.permitted_principals(
                others, "can_use", f"credential:{credential.id}", consistency="HIGHER_CONSISTENCY"
            )
        except AuthzUnavailable as error:
            raise denials.authz_unavailable() from error
        able |= {principal.id for principal in allowed}
    return able


async def require_credential_unused(
    db: AsyncSession,
    credential: Credential,
    authz: AuthzDecisions,
    *,
    viewer_id: UUID,
    leaving: UUID | None = None,
) -> None:
    """Locks the credential so nobody connects meanwhile; ``leaving``: the member being removed."""
    await db.scalar(select(Credential.id).filter_by(id=credential.id).with_for_update())
    left = set(
        await db.scalars(
            select(OrganizationMember.org_id).where(
                OrganizationMember.user_id == viewer_id, OrganizationMember.status != "active"
            )
        )
    )
    mine: list[CredentialUse] = []
    holders: defaultdict[UUID, set[UUID]] = defaultdict(set)
    for use in await _uses(db, credential.id):
        if use.user_id is None or use.user_id == leaving:
            continue
        if use.user_id != viewer_id:
            if use.org_id is not None:
                holders[use.org_id].add(use.user_id)
        elif use.org_id not in left:
            mine.append(use)
    others = await _able(db, credential, authz, holders)
    if mine or others:
        raise CredentialInUse(mine, len(others))


__all__ = ["CredentialInUse", "CredentialUse", "require_credential_unused"]
