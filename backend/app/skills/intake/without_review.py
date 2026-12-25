"""A company that turned inspection off: what its past inspections still keep closed."""

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.scoping import same_private_scope
from app.exceptions import AppError
from app.models.skill import Skill
from app.models.skill_intake import (
    SkillCatalogVerdict,
    SkillInspection,
    SkillInstallation,
    SkillIntake,
)
from app.skills.package_hash import PackageHashError, digest_package_files

from . import policy
from .evidence import decision, files, held, owner, profile_hash, require_revision
from .owner_check import waiting_changes

REFUSED = {"blocked", "rejected", "awaiting_review"}


def _still_closed() -> AppError:
    return AppError(
        "skill_held",
        "검사를 통과하지 못했거나 확인을 기다리는 버전입니다. 이전 버전으로 되돌리거나 "
        "관리자에게 스킬 검사를 켜 달라고 요청해 주세요.",
        409,
    )


def _stopped(row: SkillIntake, item: SkillInspection | None) -> bool:
    """Whether an inspection the company enforced finished without letting the files through.
    What it decided is kept on the intake; the rules may have been relaxed since. Intakes from
    before it was kept are judged by what is left of them."""
    if row.state in ("awaiting_review", "rejected"):
        return True
    if row.result:
        return row.result.get("outcome") in ("block", "review", "confirm")
    if row.inspection_id is None:
        return False
    return item is None or bool(item.report["complete"] or item.report["findings"])


async def require_not_refused(
    db: AsyncSession, skill: Skill, rules: policy.Policy, *, publish: bool = False
) -> None:
    """Nothing is inspected here any more, so a version opens as any other skill does unless
    an inspection stopped its files or someone still had to confirm them. ``publish`` also
    keeps back what the company allowed only for its own use."""
    try:
        entries = files(skill)
        tree = digest_package_files(entries)
    except (OSError, ValueError, PackageHashError):
        raise held() from None
    if skill.is_system and skill.source_marketplace_version_id:
        original = await db.get(
            SkillCatalogVerdict, skill.source_marketplace_version_id, populate_existing=True
        )
        if original and original.status == "held":
            raise _still_closed()
    link = await db.scalar(
        select(SkillInstallation)
        .filter_by(skill_id=skill.id, revision_id=skill.current_revision_id)
        .execution_options(populate_existing=True)
    )
    if link and link.hold_state == "held":
        raise _still_closed()
    allowed = link is not None and link.hold_state == "active" and owner(link) == owner(skill)
    if allowed:
        try:
            await require_revision(db, skill, entries)
        except AppError:
            allowed = False
    if allowed and not publish:
        return
    profile = profile_hash(skill)
    if not allowed and await waiting_changes(db, skill, content_hash=tree, profile_digest=profile):
        raise _still_closed()
    inspected = await db.execute(
        select(SkillIntake, SkillInspection)
        .outerjoin(SkillInspection, SkillInspection.id == SkillIntake.inspection_id)
        .where(
            SkillIntake.tenant_id == skill.tenant_id,
            SkillIntake.org_id == skill.org_id,
            SkillIntake.content_hash == tree,
            or_(
                SkillIntake.target_id == skill.id,
                same_private_scope(SkillIntake, skill)
                & SkillIntake.state.in_({"committed", *REFUSED}),
            ),
        )
        .order_by(SkillIntake.created_at.desc(), SkillIntake.id)
        .execution_options(populate_existing=True)
    )
    for row, item in inspected:
        if row.state == "committed":
            if publish and (
                item is None or decision(row, item, rules)["verdict"] == "do_not_install"
            ):
                raise _still_closed()
            return
        if _stopped(row, item):
            raise _still_closed()
