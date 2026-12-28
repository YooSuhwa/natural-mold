from __future__ import annotations

import uuid
import zipfile
import zlib
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import yaml
from anyio.to_thread import run_sync
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.skill_revision_scope import RevisionRollbackTarget, load_private_rollback_target
from app.config import settings
from app.models.skill import Skill
from app.models.skill_builder_session import JsonValue
from app.models.skill_revision import SkillRevision
from app.services.skill_revision_storage import write_skill_revision_snapshot
from app.skills import service as skill_service
from app.skills.change_scope import SkillScope, member_of
from app.skills.display_limits import DISPLAY_TEXT_SNIFF_BYTES, MAX_DISPLAY_TEXT_BYTES
from app.skills.inspector import parse_skill_md
from app.skills.package_metadata import refresh_package_metadata, sync_frontmatter
from app.skills.packager import PackageError
from app.storage.paths import company_storage_value

MAX_REVISION_FILE_PATH_CHARS = 4096


async def create_revision_for_skill(
    db: AsyncSession,
    *,
    skill: Skill,
    user_id: uuid.UUID,
    operation: str,
    source_session_id: uuid.UUID | None = None,
    parent_revision_id: uuid.UUID | None = None,
    restored_from_revision_id: uuid.UUID | None = None,
    changed_files: list[JsonValue] | None = None,
    changelog_summary: str | None = None,
    changelog_items: list[JsonValue] | None = None,
    compatibility_result: dict[str, JsonValue] | None = None,
    evaluation_summary: dict[str, JsonValue] | None = None,
    metadata_json: dict[str, JsonValue] | None = None,
    replace_requirements: bool = False,
) -> SkillRevision:
    from app.skills.intake.owner_check import record_change

    revision_id = uuid.uuid4()
    owner_check = await record_change(
        db,
        skill,
        revision_id,
        author=user_id,
        parent_id=parent_revision_id,
        restored_id=restored_from_revision_id,
        changes_run=operation != "manual_metadata_update" or replace_requirements,
    )
    revision_number = await _next_revision_number(db, skill.id)
    snapshot = await write_skill_revision_snapshot(skill, revision_number=revision_number)
    from app.skills.intake.evaluation import quality

    body = skill_service.get_file_bytes(skill, "SKILL.md").decode("utf-8", errors="replace")
    metadata_json = {
        **(metadata_json or {}),
        **owner_check,
        "execution_tree_hash": snapshot.tree_hash,
        "quality": quality(body, (skill.package_metadata or {}).get("files", [])),
    }
    revision = SkillRevision(
        id=revision_id,
        skill_id=skill.id,
        user_id=user_id,
        source_session_id=source_session_id,
        parent_revision_id=parent_revision_id,
        restored_from_revision_id=restored_from_revision_id,
        revision_number=revision_number,
        operation=operation,
        skill_version=skill.version,
        content_hash=skill.content_hash,
        storage_provider=snapshot.storage_provider,
        object_key=snapshot.object_key,
        size_bytes=snapshot.size_bytes,
        file_count=snapshot.file_count,
        changed_files=changed_files,
        changelog_summary=changelog_summary,
        changelog_items=changelog_items,
        compatibility_result=compatibility_result,
        evaluation_summary=evaluation_summary,
        metadata_json=metadata_json or {},
    )
    db.add(revision)
    await db.flush()
    if not replace_requirements:
        from app.services.skill_requirements import inherit

        await inherit(db, skill, restored_from_revision_id or parent_revision_id, revision.id)
    skill.current_revision_id = revision.id
    await db.flush()
    if (
        not replace_requirements
        and not skill.source_marketplace_item_id
        and (skill.execution_profile or {}).get("tool_dependencies")
        and (operation == "create" or operation.startswith("manual_"))
    ):
        from app.skills.catalog_bindings import bind_declared_tools

        await bind_declared_tools(db, skill, user_id)
    if operation.startswith("manual_") or operation in ("rollback", "create"):
        from app.skills.intake.workflow import revision_changed

        await revision_changed(db, skill, actor=user_id, initial=operation == "create")
    return revision


async def list_revisions(
    db: AsyncSession,
    *,
    skill: Skill,
    user_id: uuid.UUID,
    limit: int | None = 100,
) -> list[SkillRevision]:
    """리비전 목록 (최신순).

    ``limit=None``은 전수 열거 — retention prune처럼 의미상 무제한 순회가
    필요한 소비자용이다. 기본 100 창만 보면 창 밖(>100번째) 리비전이 영구히
    prune 대상에서 빠져 스냅샷 디스크가 새는 잠복 계약 파손이 된다 (R5).

    Revisions belong to the skill: the caller has already authorized ``skill``
    (``app.authz.skill_access.authorize_skill``), so ``user_id`` no longer narrows
    the history (plan 9.4, D-03; owner-only in legacy because only owners load it).
    """
    del user_id
    stmt = (
        select(SkillRevision)
        .where(SkillRevision.skill_id == skill.id)
        .order_by(desc(SkillRevision.revision_number))
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_revision(
    db: AsyncSession,
    *,
    skill: Skill,
    user_id: uuid.UUID,
    revision_id: uuid.UUID,
) -> SkillRevision | None:
    del user_id
    result = await db.execute(
        select(SkillRevision)
        .where(SkillRevision.id == revision_id, SkillRevision.skill_id == skill.id)
        .execution_options(autoflush=False, populate_existing=True)
    )
    return result.scalar_one_or_none()


async def rollback_to_revision(
    db: AsyncSession,
    *,
    skill: Skill,
    user_id: uuid.UUID,
    context: SkillScope,
    revision: SkillRevision,
    changelog_summary: str | None = None,
) -> SkillRevision:
    member = member_of(context)
    if member.user_id != user_id:
        raise SkillRevisionNotFound("revision not found")
    skill, revision = await load_private_rollback_target(
        db, RevisionRollbackTarget(skill.id, revision.id, context)
    )
    if snapshot_pruned(revision):
        raise SkillRevisionRollbackUnsupported("revision snapshot was pruned")
    parent_revision_id = skill.current_revision_id
    from app.skills.intake.owner_check import remember_keys

    await remember_keys(db, skill)
    from app.skills.intake.archive import protected_archive

    checked = await protected_archive(db, member, skill, revision, restore=True)
    try:
        zip_bytes = (
            checked
            if checked is not None
            else await run_sync(
                _read_revision_bytes, company_storage_value(revision.object_key, skill.tenant_id)
            )
        )
    except FileNotFoundError as exc:
        raise SkillRevisionSnapshotMissing("revision snapshot file is missing") from exc
    if skill.kind == "text":
        try:
            content = await run_sync(_read_skill_md, zip_bytes)
        except (zipfile.BadZipFile, zlib.error, KeyError, UnicodeDecodeError) as exc:
            raise SkillRevisionSnapshotMissing("revision snapshot is unreadable") from exc
        try:
            parse_skill_md(content, require_metadata=True)
        except (ValueError, yaml.YAMLError) as exc:
            raise SkillRevisionSnapshotMissing("revision snapshot SKILL.md is invalid") from exc
        await skill_service.update_text_content(db, skill=skill, content=content, context=context)
    else:
        if not skill.storage_path:
            raise SkillRevisionRollbackUnsupported("package skill has no storage path")
        await run_sync(_validate_package_snapshot, zip_bytes)
        from functools import partial

        from app.skills.staging import replace_files

        try:
            await run_sync(partial(replace_files, db, skill, archive=zip_bytes))
        except (PackageError, yaml.YAMLError) as exc:
            raise SkillRevisionSnapshotMissing("revision snapshot package is invalid") from exc
        refresh_package_metadata(skill)
        sync_frontmatter(skill, skill_service.get_file_bytes(skill, "SKILL.md"))
        skill.last_modified_at = datetime.now(UTC).replace(tzinfo=None)
        await db.flush()
    return await create_revision_for_skill(
        db,
        skill=skill,
        user_id=user_id,
        operation="rollback",
        parent_revision_id=parent_revision_id,
        restored_from_revision_id=revision.id,
        changelog_summary=changelog_summary,
    )


async def _next_revision_number(db: AsyncSession, skill_id: uuid.UUID) -> int:
    result = await db.execute(
        select(func.max(SkillRevision.revision_number)).where(SkillRevision.skill_id == skill_id)
    )
    current = result.scalar_one_or_none()
    if current is None:
        return 1
    return int(current) + 1


def snapshot_pruned(revision: SkillRevision) -> bool:
    return bool((revision.metadata_json or {}).get("snapshot_pruned"))


async def list_revision_files(
    revision: SkillRevision, *, checked: bytes | None = None
) -> list[tuple[str, int, bool]] | None:
    """리비전 스냅샷 zip의 파일 목록 — (path, size, is_binary).

    디스크 추출 없이 central directory + head sniff만 랜덤 액세스로 읽는다
    (전체 bytes 적재 없음, zip-slip 표면 없음). pruned는 호출 전에
    ``snapshot_pruned``로 거르고, **zip이 디스크에 없으면 None**을 반환한다
    (pruned 플래그 없이 파일만 유실된 스냅샷 — 라우터가 pruned와 동일하게
    처리해 500 대신 명시 응답을 낸다).
    """

    return await run_sync(
        _list_revision_files_sync, checked if checked is not None else revision.object_key
    )


async def load_revision_file_content(
    revision: SkillRevision, relative_path: str, *, checked: bytes | None = None
) -> str | None:
    """리비전 스냅샷의 단일 파일 텍스트 — 열거 경로와 **정확 일치**할 때만.

    traversal은 매칭 실패(None→404)로 끝난다. 바이너리(널바이트)·상한 초과·
    스냅샷 유실도 None — 표시 계층 fail-closed(드래프트 레일 뷰어와 동일,
    상한 정본은 app.skills.display_limits).
    """

    return await run_sync(
        _load_revision_file_content_sync,
        checked if checked is not None else revision.object_key,
        relative_path,
    )


def _list_revision_files_sync(object_key: str | bytes) -> list[tuple[str, int, bool]] | None:
    try:
        archive = zipfile.ZipFile(
            BytesIO(object_key)
            if isinstance(object_key, bytes)
            else _revision_snapshot_path(object_key)
        )
    except (FileNotFoundError, zipfile.BadZipFile):
        return None
    entries: list[tuple[str, int, bool]] = []
    try:
        with archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if len(info.filename) > MAX_REVISION_FILE_PATH_CHARS:
                    continue
                with archive.open(info) as handle:
                    sniff = handle.read(DISPLAY_TEXT_SNIFF_BYTES)
                entries.append((info.filename, info.file_size, b"\x00" in sniff))
    except (zipfile.BadZipFile, zlib.error):
        return None
    entries.sort(key=lambda entry: entry[0])
    return entries


def _load_revision_file_content_sync(object_key: str | bytes, relative_path: str) -> str | None:
    try:
        archive = zipfile.ZipFile(
            BytesIO(object_key)
            if isinstance(object_key, bytes)
            else _revision_snapshot_path(object_key)
        )
    except (FileNotFoundError, zipfile.BadZipFile):
        return None
    with archive:
        try:
            info = archive.getinfo(relative_path)
        except KeyError:
            return None
        if info.is_dir():
            return None
        try:
            with archive.open(info) as handle:
                raw = handle.read(MAX_DISPLAY_TEXT_BYTES + 1)
        except (zipfile.BadZipFile, zlib.error):
            return None
        if len(raw) > MAX_DISPLAY_TEXT_BYTES or b"\x00" in raw:
            return None
        return raw.decode("utf-8", errors="replace")


class SkillRevisionNotFound(LookupError):
    pass


class SkillRevisionRollbackUnsupported(RuntimeError):
    pass


class SkillRevisionSnapshotMissing(RuntimeError):
    """스냅샷 유실/손상 — 디스크 **무변경** 상태에서만 발생해야 한다.

    라우터는 이 예외(+RollbackUnsupported)만 409로 매핑한다. 변이 이후의
    FileNotFoundError를 409로 뭉개면 "아무 일 없었음" 응답 뒤에 부분 변이가
    숨는다 (R5).
    """


def _revision_snapshot_path(object_key: str) -> Path:
    path = (Path(settings.data_root) / object_key).resolve()
    root = Path(settings.data_root).resolve()
    if not path.is_relative_to(root):
        raise ValueError("skill revision path escapes data root")
    return path


def _read_revision_bytes(object_key: str) -> bytes:
    return _revision_snapshot_path(object_key).read_bytes()


def _read_skill_md(zip_bytes: bytes) -> str:
    with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
        return archive.read("SKILL.md").decode("utf-8")


def _validate_package_snapshot(zip_bytes: bytes) -> None:
    try:
        with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
            names = set(archive.namelist())
            corrupt_member = archive.testzip()
            skill_md = archive.read("SKILL.md") if "SKILL.md" in names else None
    except (zipfile.BadZipFile, zlib.error) as exc:
        raise SkillRevisionSnapshotMissing("revision snapshot zip is corrupt") from exc
    if corrupt_member is not None:
        raise SkillRevisionSnapshotMissing(
            f"revision snapshot member is corrupt: {corrupt_member!r}"
        )
    if skill_md is None:
        raise SkillRevisionSnapshotMissing("revision snapshot is missing SKILL.md")
    try:
        parse_skill_md(skill_md, require_metadata=True)
    except (ValueError, yaml.YAMLError) as exc:
        raise SkillRevisionSnapshotMissing("revision snapshot SKILL.md is invalid") from exc
