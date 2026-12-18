from __future__ import annotations

import asyncio
import hashlib
import shutil
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.marketplace.secret_scan import scan_package
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.storage.paths import ensure_relative

_PACKAGE_ROOT = Path(__file__).parent / "system_skill_packages"
_IMAGE_SKILL_DIR = _PACKAGE_ROOT / "image-generation"
_DEEP_RESEARCH_SKILL_DIR = _PACKAGE_ROOT / "deep-research"
_DOCX_SKILL_DIR = _PACKAGE_ROOT / "docx-document"
_XLSX_SKILL_DIR = _PACKAGE_ROOT / "xlsx-spreadsheet"
_PPTX_SKILL_DIR = _PACKAGE_ROOT / "pptx-presentation"
_PATENT_HWPX_SKILL_DIR = _PACKAGE_ROOT / "patent-hwpx-generator"
_OPENWIKI_SKILL_DIR = _PACKAGE_ROOT / "openwiki"

IMAGE_SKILL_REQUIREMENTS: list[dict[str, Any]] = [
    {
        "key": "image_endpoint",
        "definition_key": "openai_compatible",
        "required": True,
        "label": "Image generation endpoint",
        "description": "OpenAI-compatible image generation endpoint.",
        "fields": ["base_url", "api_key", "image_model"],
        "injection": "env",
        "scope": "user",
        "env_map": {
            "base_url": "IMAGE_API_BASE_URL",
            "api_key": "IMAGE_API_KEY",
            "image_model": "IMAGE_MODEL",
        },
    }
]

IMAGE_SKILL_EXECUTION_PROFILE: dict[str, Any] = {
    "support_level": "ready_python",
    "runners": ["python"],
    "requires_python": True,
    "timeout_seconds": 420,
}

_DEEP_RESEARCH_VERSION = "0.2.0"
_DEEP_RESEARCH_DESCRIPTION = (
    "Conduct multi-step, citation-backed research with approved search providers."
)

DEEP_RESEARCH_EXECUTION_PROFILE: dict[str, Any] = {
    "support_level": "ready_python",
    "runners": ["python"],
    "requires_network": True,
    "tool_dependencies": ["research_search"],
    "timeout_seconds": 420,
    "notes": (
        "Uses organization-approved search providers and preserves original source URLs; "
        "no user credential binding is required."
    ),
}

JS_DOCUMENT_EXECUTION_PROFILE: dict[str, Any] = {
    "support_level": "node_package",
    "runners": ["node"],
    "requires_node": True,
    "timeout_seconds": 120,
}

PYTHON_DOCUMENT_EXECUTION_PROFILE: dict[str, Any] = {
    "support_level": "ready_python",
    "runners": ["python"],
    "requires_python": True,
    "timeout_seconds": 120,
}

OPENWIKI_EXECUTION_PROFILE: dict[str, Any] = {
    "support_level": "ready_python",
    "runners": ["python"],
    "requires_python": True,
    "requires_network": True,
    "timeout_seconds": 420,
    "notes": (
        "Clones or refreshes the target git repository into the shared "
        "workspaces directory before writing wiki pages."
    ),
}

DOCUMENT_SKILL_SPECS: list[dict[str, Any]] = [
    {
        "slug": "markdown-document",
        "name": "Markdown Document",
        "description": "Create a downloadable Markdown document from a finished draft.",
        "skill_dir": _PACKAGE_ROOT / "markdown-document",
        "categories": ["document"],
        "tags": ["markdown", "document"],
        "runtime": "python",
        "artifact_extensions": ["md"],
        "execution_profile": PYTHON_DOCUMENT_EXECUTION_PROFILE,
        "release_notes": "Publish validated Markdown drafts as new documents.",
    },
    {
        "slug": "docx-document",
        "name": "DOCX Document",
        "description": "Generate DOCX report artifacts from structured content.",
        "skill_dir": _DOCX_SKILL_DIR,
        "categories": ["document"],
        "tags": ["docx", "office", "document"],
        "runtime": "node",
        "artifact_extensions": ["docx"],
        "execution_profile": JS_DOCUMENT_EXECUTION_PROFILE,
        "release_notes": "Initial built-in DOCX document generation skill.",
    },
    {
        "slug": "xlsx-spreadsheet",
        "name": "XLSX Spreadsheet",
        "description": "Generate XLSX workbook artifacts from structured sheet data.",
        "skill_dir": _XLSX_SKILL_DIR,
        "categories": ["document", "data"],
        "tags": ["xlsx", "office", "spreadsheet"],
        "runtime": "node",
        "artifact_extensions": ["xlsx"],
        "execution_profile": JS_DOCUMENT_EXECUTION_PROFILE,
        "release_notes": "Initial built-in XLSX spreadsheet generation skill.",
    },
    {
        "slug": "pptx-presentation",
        "name": "PPTX Presentation",
        "description": "Generate PPTX presentation artifacts from structured deck content.",
        "skill_dir": _PPTX_SKILL_DIR,
        "categories": ["document"],
        "tags": ["pptx", "office", "presentation"],
        "runtime": "node",
        "artifact_extensions": ["pptx"],
        "execution_profile": JS_DOCUMENT_EXECUTION_PROFILE,
        "release_notes": "Initial built-in PPTX presentation generation skill.",
    },
    {
        "slug": "patent-hwpx-generator",
        "name": "Korean Patent HWPX Generator",
        "description": (
            "Generate Korean patent-style HWPX artifacts from structured invention data."
        ),
        "skill_dir": _PATENT_HWPX_SKILL_DIR,
        "categories": ["document", "patent"],
        "tags": ["hwpx", "patent", "korean"],
        "runtime": "python",
        "artifact_extensions": ["hwpx"],
        "execution_profile": PYTHON_DOCUMENT_EXECUTION_PROFILE,
        "release_notes": "Initial built-in Korean patent HWPX generation skill.",
    },
    {
        "slug": "openwiki",
        "name": "OpenWiki",
        "description": (
            "Generate and maintain an OpenWiki documentation site for a git repository."
        ),
        "skill_dir": _OPENWIKI_SKILL_DIR,
        "categories": ["document", "development"],
        "tags": ["wiki", "docs", "documentation", "git"],
        "runtime": "python",
        "artifact_extensions": ["md"],
        "execution_profile": OPENWIKI_EXECUTION_PROFILE,
        "release_notes": "Initial built-in OpenWiki documentation skill.",
    },
]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _system_storage_root() -> Path:
    return (Path(settings.data_root) / "marketplace" / "system-skills").resolve()


def _copytree(src: Path, dest: Path) -> int:
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        src, dest, symlinks=False, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    total = 0
    for entry in dest.rglob("*"):
        if entry.is_file():
            try:
                total += entry.stat().st_size
            except OSError:
                continue
    return total


def _content_hash(path: Path) -> str:
    hasher = hashlib.sha256()
    for entry in sorted(path.rglob("*")):
        if not entry.is_file():
            continue
        if "__pycache__" in entry.parts or entry.suffix == ".pyc":
            continue
        rel = entry.relative_to(path).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        try:
            hasher.update(entry.read_bytes())
        except OSError:
            continue
    return hasher.hexdigest()


async def _next_version_number(db: AsyncSession, item_id: uuid.UUID) -> int:
    result = await db.execute(
        select(func.coalesce(func.max(MarketplaceVersion.version_number), 0)).where(
            MarketplaceVersion.item_id == item_id
        )
    )
    return int(result.scalar_one() or 0) + 1


async def _register_bundled_profile(
    db: AsyncSession, version: MarketplaceVersion, adapter: str
) -> None:
    import re

    from app.marketplace.skill_execution_profiles import register_profile
    from app.models.skill_execution import SkillProfile
    from app.services.artifacts import document_engine

    engine = document_engine.image("studio" if adapter == "image" else adapter)
    if not re.fullmatch("sha256:[0-9a-f]{64}", engine):
        return
    existing = await db.scalar(
        select(SkillProfile.profile_id).filter_by(source_version_id=version.id, hash_version=1)
    )
    if existing:
        return
    from app.marketplace.k_skill_importer import compute_content_hash
    from app.storage.paths import run_data_path_or_none

    assembled = run_data_path_or_none(version.storage_path, None) if version.storage_path else None
    if (
        not assembled
        or await asyncio.to_thread(compute_content_hash, assembled) != version.content_hash
    ):
        return
    await register_profile(
        db,
        version.id,
        assembled,
        version.content_hash or "",
        {
            "adapter": adapter,
            "adapter_version": 1,
            "image_digest": engine,
        },
    )


async def seed_default_marketplace_skills(db: AsyncSession) -> list[MarketplaceItem]:
    """Seed built-in marketplace skills that ship with the application.

    The seed creates immutable marketplace versions from package bytes under
    ``app/seed/system_skill_packages``. Re-running it only creates a new version
    when the package content hash changes.
    """

    seeded: list[MarketplaceItem] = []
    seeded.append(
        await _seed_image_generation_skill(
            db,
            skill_dir=_IMAGE_SKILL_DIR,
            storage_root=_system_storage_root(),
        )
    )
    seeded.append(
        await _seed_deep_research_skill(
            db,
            skill_dir=_DEEP_RESEARCH_SKILL_DIR,
            storage_root=_system_storage_root(),
        )
    )
    from app.services.artifacts import document_engine

    specs = list(DOCUMENT_SKILL_SPECS)
    if document_engine.enabled("docx") and document_engine.enabled("hwpx"):
        specs.append(
            {
                "slug": "verified-document",
                "name": "Verified Document",
                "description": "Create and verify Word, Excel, PowerPoint or Hangul files.",
                "skill_dir": _PACKAGE_ROOT / "verified-document",
                "categories": ["document"],
                "tags": ["docx", "xlsx", "pptx", "hwpx"],
                "runtime": "python",
                "artifact_extensions": ["docx", "xlsx", "pptx", "hwpx"],
                "execution_profile": PYTHON_DOCUMENT_EXECUTION_PROFILE,
                "release_notes": "Validate draft content before publishing a new file.",
            }
        )
    for spec in specs:
        seeded.append(
            await _seed_document_skill(
                db,
                spec=spec,
                storage_root=_system_storage_root(),
            )
        )
    from app.services import verified_skill
    from app.services.artifacts import document_engine
    from app.services.document_studio import SKILLS, originals, publish

    descriptions = {
        "xlsx-studio": ("엑셀 스튜디오", "수식, 합계, 차트가 연결된 엑셀 분석표를 만듭니다."),
        "hwpx-studio": (
            "한글 스튜디오",
            "조사와 분석표로 한글 요약 3쪽 또는 공문서형 검토안 10쪽을 만듭니다.",
        ),
        "pptx-studio": (
            "발표 스튜디오",
            "분석표와 한글 보고서를 바탕으로 차트와 표를 편집할 수 있는 발표 자료를 만듭니다.",
        ),
    }
    for slug, ext in SKILLS.items():
        if not publish.enabled(slug):
            continue
        name, description = descriptions[slug]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / slug
            original = document_engine.enabled("studio")
            if original:
                await originals.stage(root, slug, ext)
                description = f"{originals.NAMES[ext]} 원본 스킬로 {ext.upper()} 문서를 만듭니다."
            else:
                await asyncio.to_thread(shutil.copytree, _PACKAGE_ROOT / slug, root)
            (root / "scripts").mkdir()
            await asyncio.to_thread(
                shutil.copyfile, verified_skill.SCRIPT, root / "scripts/prepare.py"
            )
            seeded.append(
                await _seed_document_skill(
                    db,
                    spec={
                        "name": name,
                        "slug": slug,
                        "description": description,
                        "skill_dir": root,
                        "categories": ["document"],
                        "tags": [ext, "studio"],
                        "runtime": "python",
                        "artifact_extensions": [ext],
                        "execution_profile": PYTHON_DOCUMENT_EXECUTION_PROFILE,
                        "release_notes": description,
                        "version": "2.1.1" if original else "1.1.1",
                    },
                    storage_root=_system_storage_root(),
                )
            )
    return seeded


async def _seed_image_generation_skill(
    db: AsyncSession, *, skill_dir: Path, storage_root: Path
) -> MarketplaceItem:
    findings = await asyncio.to_thread(scan_package, skill_dir)
    if findings:
        summary = ", ".join(f"{f.path} ({f.kind})" for f in findings[:5])
        raise RuntimeError(f"default image skill contains potential secrets: {summary}")

    content_hash = await asyncio.to_thread(_content_hash, skill_dir)
    item = (
        await db.execute(
            select(MarketplaceItem)
            .where(MarketplaceItem.resource_type == "skill")
            .where(MarketplaceItem.is_system.is_(True))
            .where(
                or_(
                    MarketplaceItem.source_external_id == "image-generation",
                    MarketplaceItem.slug == "image-generation",
                )
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    if item is None:
        item = MarketplaceItem(
            id=uuid.uuid4(),
            resource_type="skill",
            owner_user_id=None,
            org_id=None,
            tenant_id=None,
            is_system=True,
            is_listed=True,
            name="Image Generation",
            slug="image-generation",
            description="연결한 모델로 이미지를 만들고 대화 속 이미지를 수정합니다.",
            visibility="system",
            status="published",
            moderation_status="approved",
            source_kind="system_seed",
            source_external_id="image-generation",
            categories=["image"],
            tags=["image", "generation"],
            locale="ko",
        )
        db.add(item)
        await db.flush()
    else:
        item.name = "Image Generation"
        item.description = "연결한 모델로 이미지를 만들고 대화 속 이미지를 수정합니다."
        item.is_listed = True
        item.source_kind = "system_seed"
        item.source_external_id = "image-generation"
        item.visibility = "system"
        item.status = "published"
        item.updated_at = _now()

    existing_version = (
        await db.execute(
            select(MarketplaceVersion)
            .where(MarketplaceVersion.item_id == item.id)
            .where(MarketplaceVersion.content_hash == content_hash)
            .order_by(MarketplaceVersion.version_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing_version is not None:
        await _register_bundled_profile(db, existing_version, "image")
        item.latest_version_id = existing_version.id
        item.published_at = item.published_at or _now()
        await db.flush()
        return item

    version_id = uuid.uuid4()
    version_dest = storage_root / str(version_id)
    total_bytes = await asyncio.to_thread(_copytree, skill_dir, version_dest)
    version_number = await _next_version_number(db, item.id)

    version = MarketplaceVersion(
        id=version_id,
        item_id=item.id,
        version_label="0.4.2",
        version_number=version_number,
        resource_type="skill",
        payload_kind="skill_package",
        payload={
            "kind": "package",
            "name": "image-generation",
            "version": "0.4.2",
            "model": "auto",
            "model_defaults": {
                "openai_compatible": "gpt-image-2",
                "openrouter": "openai/gpt-5.4-image-2",
            },
            "provider_adapter": "openai_compatible",
        },
        storage_path=ensure_relative(f"marketplace/system-skills/{version_id}"),
        content_hash=content_hash,
        size_bytes=total_bytes,
        credential_requirements=IMAGE_SKILL_REQUIREMENTS,
        execution_profile=IMAGE_SKILL_EXECUTION_PROFILE,
        release_notes="이미지 편집을 지원하는 모델로 대화 속 이미지를 수정합니다.",
        source_path="image-generation",
        created_by=None,
    )
    db.add(version)
    await db.flush()

    await _register_bundled_profile(db, version, "image")
    item.latest_version_id = version.id
    item.published_at = item.published_at or _now()
    item.updated_at = _now()
    await db.flush()
    return item


async def _seed_deep_research_skill(
    db: AsyncSession, *, skill_dir: Path, storage_root: Path
) -> MarketplaceItem:
    findings = await asyncio.to_thread(scan_package, skill_dir)
    if findings:
        summary = ", ".join(f"{f.path} ({f.kind})" for f in findings[:5])
        raise RuntimeError(f"default deep research skill contains potential secrets: {summary}")

    content_hash = await asyncio.to_thread(_content_hash, skill_dir)
    item = (
        await db.execute(
            select(MarketplaceItem)
            .where(MarketplaceItem.resource_type == "skill")
            .where(MarketplaceItem.is_system.is_(True))
            .where(
                or_(
                    MarketplaceItem.source_external_id == "deep-research",
                    MarketplaceItem.slug == "deep-research",
                )
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    if item is None:
        item = MarketplaceItem(
            id=uuid.uuid4(),
            resource_type="skill",
            owner_user_id=None,
            org_id=None,
            tenant_id=None,
            is_system=True,
            is_listed=True,
            name="Deep Research",
            slug="deep-research",
            description=_DEEP_RESEARCH_DESCRIPTION,
            visibility="system",
            status="published",
            moderation_status="approved",
            source_kind="system_seed",
            source_external_id="deep-research",
            categories=["research"],
            tags=["research", "web", "citations"],
            locale="ko",
        )
        db.add(item)
        await db.flush()
    else:
        item.name = "Deep Research"
        item.description = _DEEP_RESEARCH_DESCRIPTION
        item.tags = ["research", "web", "citations"]
        item.is_listed = True
        item.source_kind = "system_seed"
        item.source_external_id = "deep-research"
        item.visibility = "system"
        item.status = "published"
        item.updated_at = _now()

    existing_version = (
        await db.execute(
            select(MarketplaceVersion)
            .where(MarketplaceVersion.item_id == item.id)
            .where(MarketplaceVersion.content_hash == content_hash)
            .order_by(MarketplaceVersion.version_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing_version is not None:
        item.latest_version_id = existing_version.id
        item.published_at = item.published_at or _now()
        await db.flush()
        return item

    version_id = uuid.uuid4()
    version_dest = storage_root / str(version_id)
    total_bytes = await asyncio.to_thread(_copytree, skill_dir, version_dest)
    version_number = await _next_version_number(db, item.id)

    version = MarketplaceVersion(
        id=version_id,
        item_id=item.id,
        version_label=_DEEP_RESEARCH_VERSION,
        version_number=version_number,
        resource_type="skill",
        payload_kind="skill_package",
        payload={
            "kind": "package",
            "name": "deep-research",
            "version": _DEEP_RESEARCH_VERSION,
            "model": "auto",
            "tool_dependencies": ["research_search"],
        },
        storage_path=ensure_relative(f"marketplace/system-skills/{version_id}"),
        content_hash=content_hash,
        size_bytes=total_bytes,
        credential_requirements=[],
        execution_profile=DEEP_RESEARCH_EXECUTION_PROFILE,
        release_notes=(
            "Search can use an approved alternative when the primary provider is unavailable. "
            "Before updating, have an organization administrator approve a provider and set a "
            "positive monthly search limit. Update the installed skill to use research_search."
        ),
        source_path="deep-research",
        created_by=None,
    )
    db.add(version)
    await db.flush()

    item.latest_version_id = version.id
    item.published_at = item.published_at or _now()
    item.updated_at = _now()
    await db.flush()
    return item


async def _seed_document_skill(
    db: AsyncSession, *, spec: dict[str, Any], storage_root: Path
) -> MarketplaceItem:
    slug = str(spec["slug"])
    label = str(spec.get("version", "0.1.0"))
    skill_dir = Path(spec["skill_dir"])
    findings = await asyncio.to_thread(scan_package, skill_dir)
    if findings:
        summary = ", ".join(f"{f.path} ({f.kind})" for f in findings[:5])
        raise RuntimeError(f"default document skill {slug} contains potential secrets: {summary}")

    content_hash = await asyncio.to_thread(_content_hash, skill_dir)
    item = (
        await db.execute(
            select(MarketplaceItem)
            .where(MarketplaceItem.resource_type == "skill")
            .where(MarketplaceItem.is_system.is_(True))
            .where(or_(MarketplaceItem.source_external_id == slug, MarketplaceItem.slug == slug))
            .limit(1)
        )
    ).scalar_one_or_none()

    if item is None:
        item = MarketplaceItem(
            id=uuid.uuid4(),
            resource_type="skill",
            owner_user_id=None,
            org_id=None,
            tenant_id=None,
            is_system=True,
            is_listed=True,
            name=str(spec["name"]),
            slug=slug,
            description=str(spec["description"]),
            visibility="system",
            status="published",
            moderation_status="approved",
            source_kind="system_seed",
            source_external_id=slug,
            categories=list(spec["categories"]),
            tags=list(spec["tags"]),
            locale="ko",
        )
        db.add(item)
        await db.flush()
    else:
        item.name = str(spec["name"])
        item.description = str(spec["description"])
        item.is_listed = True
        item.source_kind = "system_seed"
        item.source_external_id = slug
        item.visibility = "system"
        item.status = "published"
        item.categories = list(spec["categories"])
        item.tags = list(spec["tags"])
        item.updated_at = _now()

    existing_version = (
        await db.execute(
            select(MarketplaceVersion)
            .where(MarketplaceVersion.item_id == item.id)
            .where(MarketplaceVersion.content_hash == content_hash)
            .order_by(MarketplaceVersion.version_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    adapter = (
        "studio"
        if slug in {"hwpx-studio", "pptx-studio", "xlsx-studio"}
        else "diagram"
        if slug == "diagram-design"
        else None
    )
    if existing_version is not None:
        if adapter:
            await _register_bundled_profile(db, existing_version, adapter)
        item.latest_version_id = existing_version.id
        item.published_at = item.published_at or _now()
        await db.flush()
        return item

    version_id = uuid.uuid4()
    version_dest = storage_root / str(version_id)
    total_bytes = await asyncio.to_thread(_copytree, skill_dir, version_dest)
    version_number = await _next_version_number(db, item.id)

    version = MarketplaceVersion(
        id=version_id,
        item_id=item.id,
        version_label=label,
        version_number=version_number,
        resource_type="skill",
        payload_kind="skill_package",
        payload={
            "kind": "package",
            "name": slug,
            "version": label,
            "runtime": spec["runtime"],
            "artifact_extensions": list(spec["artifact_extensions"]),
        },
        storage_path=ensure_relative(f"marketplace/system-skills/{version_id}"),
        content_hash=content_hash,
        size_bytes=total_bytes,
        credential_requirements=[],
        execution_profile=dict(spec["execution_profile"]),
        release_notes=str(spec["release_notes"]),
        source_path=slug,
        created_by=None,
    )
    db.add(version)
    await db.flush()

    if adapter:
        await _register_bundled_profile(db, version, adapter)
    item.latest_version_id = version.id
    item.published_at = item.published_at or _now()
    item.updated_at = _now()
    await db.flush()
    return item


__all__ = [
    "DEEP_RESEARCH_EXECUTION_PROFILE",
    "DOCUMENT_SKILL_SPECS",
    "IMAGE_SKILL_EXECUTION_PROFILE",
    "IMAGE_SKILL_REQUIREMENTS",
    "JS_DOCUMENT_EXECUTION_PROFILE",
    "OPENWIKI_EXECUTION_PROFILE",
    "PYTHON_DOCUMENT_EXECUTION_PROFILE",
    "seed_default_marketplace_skills",
]
