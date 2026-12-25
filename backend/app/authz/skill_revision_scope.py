"""Persisted rollback targets precede snapshot access and file mutations."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.error_codes import skill_not_found
from app.models.skill import Skill
from app.models.skill_revision import SkillRevision
from app.skills.change_scope import SkillScope, load_for_change


@dataclass(frozen=True, slots=True)
class RevisionRollbackTarget:
    skill_id: UUID
    revision_id: UUID
    context: SkillScope


async def load_private_rollback_target(
    db: AsyncSession, target: RevisionRollbackTarget
) -> tuple[Skill, SkillRevision]:
    skill = await load_for_change(db, target.skill_id, target.context, for_update=True)
    revision = await db.scalar(
        select(SkillRevision)
        .where(SkillRevision.id == target.revision_id, SkillRevision.skill_id == skill.id)
        .execution_options(populate_existing=True, autoflush=False)
    )
    if revision is None:
        raise skill_not_found()
    return skill, revision
