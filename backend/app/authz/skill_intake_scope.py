"""D may inspect only revisions and installation links of their persisted owner."""

from sqlalchemy import and_

from app.models.skill import Skill
from app.models.skill_intake import SkillInstallation
from app.models.skill_revision import SkillRevision


def revision_parent():
    return and_(Skill.user_id == SkillRevision.user_id, Skill.id == SkillRevision.skill_id)


def installed_parent():
    return and_(
        SkillInstallation.user_id == Skill.user_id,
        SkillInstallation.skill_id == Skill.id,
        SkillInstallation.org_id == Skill.org_id,
        SkillInstallation.tenant_id == Skill.tenant_id,
        SkillInstallation.revision_id == Skill.current_revision_id,
    )


def own_revisions(ctx, skill_id):
    return and_(SkillRevision.skill_id == skill_id, SkillRevision.user_id == ctx.user_id)
