"""Run the normal platform inspection loop against a disposable scripted database."""

import asyncio
import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import settings
from app.database import engine, platform_session
from app.models.marketplace import MarketplaceItem
from app.skills.intake import catalog, scanner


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
            versions = (await db.scalars(catalog.originals())).all()
            if not versions:
                raise RuntimeError("No system skills seeded")
            for _ in versions:
                if not await catalog.inspect_next(db):
                    break
            for version in versions:
                slug = await db.scalar(
                    select(MarketplaceItem.slug).where(MarketplaceItem.id == version.item_id)
                )
                if slug in {
                    "docx-document",
                    "pptx-presentation",
                    "xlsx-spreadsheet",
                    "markdown-document",
                    "patent-hwpx-generator",
                    "deep-research",
                    "verified-document",
                }:
                    await catalog.require_original(db, version.id)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
