"""Historical revision reads and recovery consume the same verified archive bytes."""

import zipfile
import zlib
from io import BytesIO

from anyio.to_thread import run_sync
from sqlalchemy import select

from app.config import settings
from app.exceptions import AppError
from app.models.skill_intake import SkillInstallation
from app.skills.package_hash import PackageHashError, digest_package_files, manifest
from app.skills.packager import PackageError, extract_package
from app.skills.staging import staging, validate
from app.storage.paths import resolve_company_data_path

from . import policy
from .evidence import held, matches_revision, owner, verify
from .owner_check import waiting_changes


def checked_archive(revision, skill) -> tuple[bytes, str]:
    suffix = f"skill-revisions/{skill.id}/r{revision.revision_number}/skill.zip"
    if (
        revision.storage_provider != "local"
        or revision.skill_id != skill.id
        or revision.object_key not in (suffix, f"tenants/{skill.tenant_id}/{suffix}")
        or (revision.metadata_json or {}).get("snapshot_pruned")
    ):
        raise held()
    try:
        path = resolve_company_data_path(revision.object_key, skill.tenant_id)
        if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
            raise held()
        with path.open("rb") as stream:
            raw = stream.read(settings.skill_max_package_bytes + 1)
        with staging(skill.tenant_id) as root:
            extract_package(raw, root)
            validate(root)
            entries = list(manifest(root, settings.skill_max_package_bytes))
            if not matches_revision(revision, entries):
                raise held()
            with zipfile.ZipFile(BytesIO(raw)) as archive:
                if sorted(archive.namelist()) != [name for name, _ in entries]:
                    raise held()
            return raw, digest_package_files(entries)
    except (
        ValueError,
        OSError,
        AppError,
        PackageHashError,
        PackageError,
        zipfile.BadZipFile,
        zlib.error,
        RuntimeError,
    ):
        raise held() from None


async def protected_archive(db, ctx, skill, revision, *, restore=False):
    rules = await policy.current(db, ctx.tenant_id)
    if rules.mode != "enforce" and not await db.scalar(
        select(SkillInstallation.id).filter_by(**owner(skill), skill_id=skill.id).limit(1)
    ):
        return None
    if not restore:
        if skill.user_id != ctx.user_id and revision.id != skill.current_revision_id:
            raise held()
        if revision.id == skill.current_revision_id and not (
            skill.user_id == ctx.user_id and await waiting_changes(db, skill)
        ):
            await verify(db, ctx, skill, required=rules.mode == "enforce")
    raw, _ = await run_sync(checked_archive, revision, skill)
    return raw
