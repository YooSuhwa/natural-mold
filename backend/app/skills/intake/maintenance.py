"""One pass per scheduler hour. Discovery sees IDs only. Recheck as the owner."""

import logging
from datetime import timedelta

from sqlalchemy import and_, or_, select

from app.authz.org_context import OrgContext
from app.database import tenant_session
from app.models.organization import Tenant
from app.models.skill import Skill
from app.models.skill_intake import SkillInspection, SkillInstallation, SkillIntake

from . import policy, scanner, workflow
from .evidence import now, scope


async def backfill(platform, maker):
    eligible = []
    for tenant_id in await platform.scalars(select(Tenant.id).filter_by(status="active")):
        rules = await policy.current(platform, tenant_id)
        if rules.mode == "enforce" and not rules.stopped and "existing" in rules.sources:
            eligible.append(tenant_id)
    if not eligible:
        return 0
    fingerprint = scanner.fingerprint()
    pending = (
        select(SkillIntake.id)
        .where(
            SkillIntake.target_id == Skill.id, SkillIntake.created_at > now() - timedelta(hours=1)
        )
        .exists()
    )
    query = (
        select(Skill.id, Skill.org_id, Skill.tenant_id, Skill.user_id, Skill.current_revision_id)
        .outerjoin(
            SkillInstallation,
            and_(
                SkillInstallation.skill_id == Skill.id,
                SkillInstallation.revision_id == Skill.current_revision_id,
            ),
        )
        .outerjoin(SkillInspection, SkillInstallation.inspection_id == SkillInspection.id)
        .where(
            Skill.tenant_id.in_(eligible),
            Skill.org_id.is_not(None),
            Skill.user_id.is_not(None),
            ~pending,
            or_(
                SkillInstallation.id.is_(None),
                and_(
                    SkillInstallation.hold_state == "active",
                    or_(
                        SkillInspection.expires_at <= now(),
                        SkillInspection.fingerprint != fingerprint,
                    ),
                ),
            ),
        )
        .order_by(Skill.id)
        .limit(60)
    )
    targets = (await platform.execute(query)).all()
    await platform.commit()
    count = 0
    for key, org, company, user, revision in targets:
        ctx = OrgContext(org, company, user)
        try:
            async with tenant_session(ctx, maker=maker) as db:
                skill = await db.scalar(
                    select(Skill).filter_by(id=key, **scope(ctx)).with_for_update()
                )
                if not skill or skill.current_revision_id != revision:
                    continue
                await workflow.submit(
                    db,
                    ctx,
                    f"scheduled/{key}/{revision}/{fingerprint}/{now().date()}",
                    "existing",
                    skill,
                )
                count += 1
        except Exception:
            logging.getLogger(__name__).warning("Reinspection deferred for skill %s", key)
    return count


async def sweep_abandoned(platform):
    """Reclaim untracked staging roots after a crash, from the retention leader only."""
    import asyncio
    import shutil
    from pathlib import Path
    from uuid import UUID

    from app.config import settings

    cutoff = (now() - timedelta(hours=23)).timestamp()
    tenants = (await asyncio.to_thread(Path(settings.data_root).resolve)) / "tenants"
    if tenants.is_symlink():
        return 0
    count = 0
    for tenant in await platform.scalars(select(Tenant.id)):
        company = tenants / str(tenant)
        root = company / "skill-intake"
        if company.is_symlink() or root.is_symlink() or not root.is_dir():
            continue
        candidates = {}
        for path in root.iterdir():
            try:
                uid = UUID(path.name)
                if (
                    path.name == str(uid)
                    and not path.is_symlink()
                    and path.is_dir()
                    and path.stat().st_mtime <= cutoff
                ):
                    candidates[uid] = path
            except (ValueError, FileNotFoundError):
                continue
        ids = list(candidates)
        for start in range(0, len(ids), 250):
            batch = ids[start : start + 250]
            keep = set(
                await platform.scalars(
                    select(SkillIntake.id).where(
                        SkillIntake.tenant_id == tenant,
                        SkillIntake.id.in_(batch),
                        SkillIntake.state.not_in(workflow.CLOSED),
                    )
                )
            )
            for uid in set(batch) - keep:
                path = candidates[uid]
                if not path.is_symlink() and path.is_dir() and path.stat().st_mtime <= cutoff:
                    await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)
                    count += int(not path.exists())
    return count
