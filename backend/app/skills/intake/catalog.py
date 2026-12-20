"""Platform originals have no tenant or job actor. Only the scheduler writes their verdicts."""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import or_, select

from app.exceptions import AppError
from app.marketplace.install.snapshot import _copy_snapshot
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.models.skill_intake import PlatformSkillInspection, SkillCatalogVerdict
from app.services.execution_contract.identity import digest
from app.skills.package_hash import PackageHashError, compute_package_tree_hash
from app.skills.staging import staging

from . import policy, scanner
from .evidence import held, now, utc


def originals():
    return (
        select(MarketplaceVersion)
        .join(MarketplaceItem, MarketplaceVersion.item_id == MarketplaceItem.id)
        .where(
            MarketplaceItem.tenant_id.is_(None),
            MarketplaceItem.org_id.is_(None),
            MarketplaceItem.owner_user_id.is_(None),
            MarketplaceItem.is_system.is_(True),
            MarketplaceItem.status == "published",
            MarketplaceItem.visibility == "system",
            MarketplaceItem.resource_type == "skill",
            MarketplaceVersion.resource_type == "skill",
        )
    )


def declaration(version):
    return digest(
        [
            str(version.id),
            version.content_hash,
            version.payload,
            version.credential_requirements,
            version.execution_profile,
            version.source_commit,
        ]
    )


async def inspect_next(platform, *, still_leader=None):
    from app.agent_runtime.personal_sandbox_document import BUNDLED_DOCUMENT_HASHES

    if not scanner.configured():
        return False
    fp = scanner.fingerprint()
    candidate = (
        await platform.execute(
            originals()
            .add_columns(SkillCatalogVerdict.inspection_id)
            .outerjoin(SkillCatalogVerdict, SkillCatalogVerdict.version_id == MarketplaceVersion.id)
            .where(
                or_(
                    SkillCatalogVerdict.version_id.is_(None),
                    SkillCatalogVerdict.fingerprint != fp,
                    SkillCatalogVerdict.expires_at <= now() + timedelta(hours=1),
                )
            )
            .order_by(
                (
                    MarketplaceItem.slug.in_(tuple(BUNDLED_DOCUMENT_HASHES))
                    & (MarketplaceItem.latest_version_id == MarketplaceVersion.id)
                ).desc(),
                SkillCatalogVerdict.expires_at.asc().nulls_first(),
                MarketplaceVersion.id,
            )
            .limit(1)
        )
    ).one_or_none()
    if not candidate:
        return False
    version, previous = candidate
    key, profile = version.id, declaration(version)
    await platform.commit()
    tree = "0" * 64
    status = "held"
    try:
        async with asyncio.timeout(270):
            with staging(None) as root:
                source = root / "source"
                await _copy_snapshot(version, source, None)
                tree = await asyncio.to_thread(compute_package_tree_hash, source)
                if tree != version.content_hash:
                    from app.marketplace.k_skill_importer import compute_content_hash

                    if (
                        await asyncio.to_thread(compute_content_hash, source)
                        != version.content_hash
                    ):
                        raise ValueError
                scanner.profile(
                    source,
                    name=version.payload.get("name", ""),
                    description=None,
                    external={
                        "credential_requirements": version.credential_requirements or [],
                        "execution_profile": version.execution_profile or {},
                    },
                )
                report = await scanner.scan(source, version.execution_profile or {})
                if tree != await asyncio.to_thread(compute_package_tree_hash, source):
                    raise ValueError
                result = policy.decide(policy.Policy(), report, {"source": "marketplace"})
                if result["decision"] in ("allow", "confirm"):
                    status = "eligible"
    except (AppError, OSError, ValueError, TimeoutError, PackageHashError):
        report = {"version": 1, "complete": False, "reason": "source_unavailable"}
    if still_leader and not await still_leader():
        return False
    current = await platform.scalar(
        originals()
        .where(MarketplaceVersion.id == key)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if not current or declaration(current) != profile or scanner.fingerprint() != fp:
        await platform.rollback()
        return False
    old = await platform.get(SkillCatalogVerdict, key, populate_existing=True, with_for_update=True)
    if (old.inspection_id if old else None) != previous:
        await platform.rollback()
        return False
    attempt = PlatformSkillInspection(
        version_id=key,
        fingerprint=fp,
        content_hash=tree,
        report=report,
        report_digest=digest(report),
    )
    platform.add(attempt)
    await platform.flush()
    if (status == "held" and (not old or old.status != "held")) or (
        old and old.status == "held" and status != "held"
    ):
        await notify_affected(platform, key, status)
    await platform.merge(
        SkillCatalogVerdict(
            version_id=key,
            inspection_id=attempt.id,
            status=status,
            fingerprint=fp,
            content_hash=tree,
            profile_digest=profile,
            expires_at=now()
            + (
                timedelta(hours=24 if status == "held" else 168)
                if report.get("complete")
                else timedelta(hours=1, minutes=2)
            ),
        )
    )
    await platform.commit()
    if status == "held":
        logging.getLogger(__name__).warning("Platform skill version %s held after inspection", key)
    return True


async def require_original(db, version_id, tree=None):
    if not version_id:
        raise held()
    result = (
        await db.execute(
            originals()
            .add_columns(SkillCatalogVerdict)
            .join(SkillCatalogVerdict, SkillCatalogVerdict.version_id == MarketplaceVersion.id)
            .where(MarketplaceVersion.id == version_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not result:
        raise held()
    version, verdict = result
    if (
        verdict.status != "eligible"
        or utc(verdict.expires_at) <= now()
        or verdict.fingerprint != scanner.fingerprint()
        or verdict.profile_digest != declaration(version)
        or tree is not None
        and tree != verdict.content_hash
    ):
        raise held()
    return str(verdict.inspection_id)


async def notify_affected(platform, version_id, status):
    from app.models.skill import Skill

    from .notices import dispatch

    targets = await platform.execute(
        select(Skill.tenant_id, Skill.org_id, Skill.user_id)
        .where(
            Skill.source_marketplace_version_id == version_id,
            Skill.is_system.is_(True),
            Skill.tenant_id.is_not(None),
            Skill.org_id.is_not(None),
        )
        .distinct()
    )
    for company, org, user in targets:
        await dispatch(
            platform,
            company,
            org,
            user,
            version_id,
            "platform_held" if status == "held" else "platform_restored",
            admins=True,
        )
