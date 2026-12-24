"""Run the normal platform inspection loop against a disposable scripted database."""

import asyncio
import os
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import engine, platform_session
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.models.skill_intake import PlatformSkillInspection, SkillCatalogVerdict
from app.skills.intake import catalog, scanner

REQUIRED = {
    "docx-document",
    "pptx-presentation",
    "xlsx-spreadsheet",
    "markdown-document",
    "patent-hwpx-generator",
    "deep-research",
    "verified-document",
}


async def inspect(db: AsyncSession) -> None:
    skills = (
        await db.execute(
            catalog.originals().with_only_columns(MarketplaceVersion.id, MarketplaceItem.slug)
        )
    ).all()
    if not skills:
        raise RuntimeError("No system skills seeded")
    for _ in skills:
        await catalog.inspect_next(db)
    held = await db.execute(
        catalog.originals()
        .with_only_columns(MarketplaceItem.slug, PlatformSkillInspection.report)
        .join(SkillCatalogVerdict, SkillCatalogVerdict.version_id == MarketplaceVersion.id)
        .join(
            PlatformSkillInspection,
            PlatformSkillInspection.id == SkillCatalogVerdict.inspection_id,
        )
        .where(SkillCatalogVerdict.status == "held", MarketplaceItem.slug.in_(REQUIRED))
    )
    if reasons := [f"{slug}: {report}" for slug, report in held]:
        raise RuntimeError("\n".join(["The E2E specs need skills that were held", *reasons]))
    for version_id, slug in skills:
        if slug in REQUIRED:
            await catalog.require_original(db, version_id)


async def main() -> None:
    url = make_url(settings.database_url)
    if not (
        settings.app_env == "dev"
        and settings.e2e_seed_user_enabled
        and os.getenv("E2E_PROJECT") in {"scripted-full", "scripted-protected-webkit"}
        and Path(os.getenv("MOLDY_TEST_RUN_ROOT", "")).is_absolute()
        and url.host in {"127.0.0.1", "localhost"}
        and (url.database or "").startswith("moldy_e2e_scripted_")
    ):
        raise RuntimeError("Expected an isolated scripted database")
    if not scanner.configured():
        raise RuntimeError("Install the pinned skill inspector before running skill E2E tests")
    try:
        async with platform_session("scheduler.retention_gc") as db:
            await inspect(db)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
