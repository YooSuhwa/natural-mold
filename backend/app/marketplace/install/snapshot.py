"""Storage / snapshot helpers for the marketplace install flow — BE-S3
split of ``install_service``. Function bodies are moved verbatim; only
import plumbing changed.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path, PurePosixPath

from app.error_codes import marketplace_invalid_package
from app.marketplace.install.common import _payload_skill_kind
from app.models.marketplace import MarketplaceVersion
from app.models.skill import Skill
from app.skills.package_hash import PackageHashError, compute_package_tree_hash
from app.storage.paths import resolve_data_path, run_data_path_or_none, skill_storage_dir


def _skill_dir(skill_id: uuid.UUID, tenant_id: uuid.UUID | None) -> str:
    """Relative directory for a new install: the company folder (I-08, ADR-018)."""

    return skill_storage_dir(skill_id, tenant_id)


def _existing_skill_dir(skill: Skill) -> str:
    """Keep an installed skill where it is (legacy rows are not moved, I-08)."""

    if not skill.storage_path:
        return _skill_dir(skill.id, skill.tenant_id)
    if skill.kind == "text":
        return str(PurePosixPath(skill.storage_path).parent)
    return skill.storage_path


def _target_for(skill_dir: str) -> Path:
    return resolve_data_path(skill_dir)


def _rel_install_storage(skill_dir: str, version: MarketplaceVersion) -> str:
    """text-kind → ``<dir>/SKILL.md`` (file); package-kind → ``<dir>``."""

    suffix = "/SKILL.md" if _payload_skill_kind(version) == "text" else ""
    return f"{skill_dir}{suffix}"


async def _copy_snapshot(
    version: MarketplaceVersion, target: Path, tenant_id: uuid.UUID | None
) -> str:
    """Copy the version's on-disk snapshot to ``target``.

    Raises ``marketplace_invalid_package`` when the snapshot is missing
    or unreadable. Off the main event loop to keep the request hot path
    responsive on big packages.
    """

    if not version.storage_path:
        raise marketplace_invalid_package("version has no storage snapshot")

    src = run_data_path_or_none(version.storage_path, tenant_id)
    if src is None:
        raise marketplace_invalid_package("version snapshot belongs to another company")
    exists, is_file = await asyncio.to_thread(_probe_path, src)
    if not exists:
        raise marketplace_invalid_package(
            f"version snapshot missing on disk: {version.storage_path}"
        )

    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)

    try:
        if is_file:
            await asyncio.to_thread(_copy_text_snapshot, src, target)
        else:
            from app.skills.package_hash import manifest

            def copy():
                target.mkdir(parents=True)
                for path, body in manifest(src):
                    dest = target / path
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(body)

            await asyncio.to_thread(copy)
        from app.skills.staging import validate

        await asyncio.to_thread(validate, target)
        if _payload_skill_kind(version) == "package":
            return await asyncio.to_thread(compute_package_tree_hash, target)
        return version.content_hash
    except (OSError, shutil.Error, PackageHashError) as exc:
        await asyncio.to_thread(shutil.rmtree, target, ignore_errors=True)
        raise marketplace_invalid_package(f"copy failed: {exc}") from exc


def _probe_path(p: Path) -> tuple[bool, bool]:
    """Return ``(exists, is_file)`` in a single stat. Sync helper for
    ``asyncio.to_thread`` so async callers stay ASYNC240-clean."""

    if not p.exists():
        return False, False
    return True, p.is_file()


def _rmtree_skill_storage(p: Path) -> None:
    """Remove a skill storage path safely. For text skills ``p`` is the
    SKILL.md file path — climb one level to wipe the wrapping dir."""

    target = p.parent if p.is_file() else p
    shutil.rmtree(target, ignore_errors=True)


def _copy_text_snapshot(src: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, target / "SKILL.md")


async def _replace_skill_snapshot(version: MarketplaceVersion, skill: Skill) -> str:
    """Replace an installed skill's on-disk bytes while preserving its id."""

    from app.storage.paths import tenant_relative

    directory = tenant_relative(skill.tenant_id, f"skill-versions/{skill.id}/{uuid.uuid4()}")
    target = _target_for(directory)
    tmp = target.with_suffix(".update.tmp")
    if tmp.exists():
        await asyncio.to_thread(shutil.rmtree, tmp, ignore_errors=True)

    digest = await _copy_snapshot(version, tmp, skill.tenant_id)
    try:
        await asyncio.to_thread(tmp.rename, target)
        skill.storage_path = directory + "/SKILL.md" if skill.kind == "text" else directory
        return digest
    except Exception:
        await asyncio.to_thread(shutil.rmtree, tmp, ignore_errors=True)
        raise
