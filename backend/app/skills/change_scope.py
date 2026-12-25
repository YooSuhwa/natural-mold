"""Which skill a change may touch: the caller's own, or the one the route was allowed on."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import org_scoped, private_scoped
from app.error_codes import skill_not_found
from app.models.skill import Skill


@dataclass(frozen=True, slots=True)
class AllowedSkill:
    """The one skill on which OpenFGA allowed ``caller`` this change, owned or not."""

    skill_id: UUID
    caller: OrgContext


type SkillScope = OrgContext | AllowedSkill


def member_of(scope: SkillScope) -> OrgContext:
    return scope.caller if isinstance(scope, AllowedSkill) else scope


async def load_for_change(
    db: AsyncSession, skill_id: UUID, scope: SkillScope, *, for_update: bool = False
) -> Skill:
    member = member_of(scope)
    await require_private_actor(db, member)
    query = select(Skill).where(Skill.id == skill_id)
    if isinstance(scope, AllowedSkill):
        query = org_scoped(query, Skill, member).where(Skill.id == scope.skill_id)
    else:
        query = private_scoped(query, Skill, member)
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    skill = await db.scalar(query)
    if skill is None:
        raise skill_not_found()
    return skill
