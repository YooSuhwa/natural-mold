from __future__ import annotations

import re
from pathlib import Path
from zipfile import ZipFile, is_zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.storage.paths import resolve_data_path

PACKAGES = Path(__file__).resolve().parents[1] / "app/seed/system_skill_packages"
READS_TO_THE_END = re.compile(r"(?:cat|less|head|tail|grep|find)\s+(?=([^|&;\n]*))", re.IGNORECASE)


def test_system_skills_have_no_line_that_is_slow_to_inspect() -> None:
    """The inspector gives up on a file when one of its patterns needs 0.25 s of CPU time.

    After each of these words it reads to the end of the line. A long line with many of them
    is only inspected on a fast computer, and the skill is held on a slow one.
    """
    for path in (path for path in PACKAGES.rglob("*") if path.is_file()):
        contents = {path.name: path.read_bytes()}
        if is_zipfile(path):
            with ZipFile(path) as archive:
                contents = {name: archive.read(name) for name in archive.namelist()}
        for name, content in contents.items():
            lines = READS_TO_THE_END.findall(content.decode(errors="replace"))
            assert sum(map(len, lines)) < 200_000, (
                f"Break the long line of {name} in {path.relative_to(PACKAGES)}. A line break "
                "in place of a space inside a tag keeps an XML document the same."
            )


def test_patent_template_has_no_static_previews() -> None:
    path = PACKAGES / "patent-hwpx-generator/assets/template.hwpx"
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        assert archive.read("mimetype") == b"application/hwp+zip"
        assert not any(name.startswith("Preview/") for name in archive.namelist())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slug", "runner", "extension"),
    [
        ("markdown-document", "python", "md"),
        ("docx-document", "node", "docx"),
        ("xlsx-spreadsheet", "node", "xlsx"),
        ("pptx-presentation", "node", "pptx"),
        ("patent-hwpx-generator", "python", "hwpx"),
        ("openwiki", "python", "md"),
    ],
)
async def test_seed_default_document_skills_create_system_items(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    slug: str,
    runner: str,
    extension: str,
) -> None:
    from app.seed import default_marketplace_skills

    monkeypatch.setattr(default_marketplace_skills.settings, "data_root", str(tmp_path))

    await default_marketplace_skills.seed_default_marketplace_skills(db)
    await db.commit()

    item = (
        await db.execute(
            select(MarketplaceItem).where(
                MarketplaceItem.source_kind == "system_seed",
                MarketplaceItem.source_external_id == slug,
            )
        )
    ).scalar_one()
    assert item.is_system is True
    assert item.is_listed is True
    assert item.visibility == "system"
    assert item.status == "published"
    assert item.slug == slug
    assert item.latest_version_id is not None

    version = await db.get(MarketplaceVersion, item.latest_version_id)
    assert version is not None
    assert version.payload is not None
    assert version.execution_profile is not None
    assert version.payload["name"] == slug
    assert version.payload["kind"] == "package"
    assert runner in version.execution_profile["runners"]
    assert extension in version.payload["artifact_extensions"]
    assert version.credential_requirements == []
    assert version.storage_path is not None
    assert version.storage_path.startswith("marketplace/system-skills/")
    assert (resolve_data_path(version.storage_path) / "SKILL.md").exists()


@pytest.mark.asyncio
async def test_seed_default_document_skills_are_idempotent(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.seed import default_marketplace_skills

    monkeypatch.setattr(default_marketplace_skills.settings, "data_root", str(tmp_path))

    await default_marketplace_skills.seed_default_marketplace_skills(db)
    await default_marketplace_skills.seed_default_marketplace_skills(db)
    await db.commit()

    for spec in default_marketplace_skills.DOCUMENT_SKILL_SPECS:
        slug = spec["slug"]
        items = (
            (
                await db.execute(
                    select(MarketplaceItem).where(
                        MarketplaceItem.source_kind == "system_seed",
                        MarketplaceItem.source_external_id == slug,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(items) == 1

        versions = (
            (
                await db.execute(
                    select(MarketplaceVersion).where(MarketplaceVersion.item_id == items[0].id)
                )
            )
            .scalars()
            .all()
        )
        assert len(versions) == 1
