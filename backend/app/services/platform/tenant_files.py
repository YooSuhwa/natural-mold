"""A company's files on disk: export entries and permanent-purge cleanup (I-07).

Collected from the company's rows before anything is deleted:

* conversations: checkpoints, internal offloads, attachment blobs and the local artifact
  tree, removed through the retention cleanup (``retention.conversations.clean_up_files``);
* attachments staged without a conversation;
* Room file object keys, including unlinked leases in object storage;
* agents: the avatar directory and the runtime ``agents/<id>`` directory;
* skills: the company skill's own storage directory (only a directory named after the
  skill id, so a shared or system package directory is never touched);
* finished export archives;
* the company folders ``tenants/<tenant_id>/`` I-08 writes under each storage root —
  uploads, artifacts and ``data_root`` (skills, skill revisions, company marketplace
  version snapshots) — guarded so a symlinked or escaping folder is never followed.

The purge records these targets before deleting rows. Object storage cleanup is
idempotent; an unsuccessful delete leaves the receipt pending for the next run.
"""

import logging
import shutil
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from anyio.to_thread import run_sync
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import runtime_data_dir
from app.config import settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.message_attachment import MessageAttachment
from app.models.room_file import RoomFileObject
from app.models.skill import Skill
from app.models.tenant_export import TenantExport
from app.services.agent_image_paths import (
    agent_image_dir,
    is_render_name,
    resolve_agent_image_path,
)
from app.services.retention.conversations import (
    DeletedConversation,
    _artifact_root,
    clean_up_files,
)
from app.storage.object_store import delete_room_file_object, get_object_store
from app.storage.paths import TENANTS_DIR, resolve_data_path

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CompanyFiles:
    conversations: list[DeletedConversation] = field(default_factory=list)
    attachments: list[tuple[UUID, Path]] = field(default_factory=list)
    room_objects: list[tuple[UUID, UUID]] = field(default_factory=list)
    agent_dirs: list[tuple[str, Path]] = field(default_factory=list)
    agent_images: list[Path] = field(default_factory=list)
    skill_dirs: list[tuple[UUID, Path]] = field(default_factory=list)
    exports: list[Path] = field(default_factory=list)
    company_dirs: list[tuple[str, Path]] = field(default_factory=list)


def files_to_json(files: CompanyFiles) -> dict[str, list[list[str]]]:
    """The cleanup targets as JSON (kept on the purge receipt after the rows are gone)."""
    return {
        "conversations": [
            [str(c.conversation_id), str(c.owner_id), *c.attachment_paths]
            for c in files.conversations
        ],
        "attachments": [[str(i), str(p)] for i, p in files.attachments],
        "room_objects": [[str(room), str(obj)] for room, obj in files.room_objects],
        "agent_dirs": [[name, str(p)] for name, p in files.agent_dirs],
        "agent_images": [[str(p)] for p in files.agent_images],
        "skill_dirs": [[str(i), str(p)] for i, p in files.skill_dirs],
        "exports": [[str(p)] for p in files.exports],
        "company_dirs": [[name, str(p)] for name, p in files.company_dirs],
    }


def files_from_json(raw: Mapping[str, Any]) -> CompanyFiles:
    def rows(key: str) -> list[list[str]]:
        return [list(map(str, row)) for row in raw.get(key, [])]

    return CompanyFiles(
        conversations=[
            DeletedConversation(UUID(row[0]), UUID(row[1]), tuple(row[2:]))
            for row in rows("conversations")
        ],
        attachments=[(UUID(i), Path(p)) for i, p in rows("attachments")],
        room_objects=[(UUID(room), UUID(obj)) for room, obj in rows("room_objects")],
        agent_dirs=[(name, Path(p)) for name, p in rows("agent_dirs")],
        agent_images=[Path(row[0]) for row in rows("agent_images")],
        skill_dirs=[(UUID(i), Path(p)) for i, p in rows("skill_dirs")],
        exports=[Path(row[0]) for row in rows("exports")],
        company_dirs=[(name, Path(p)) for name, p in rows("company_dirs")],
    )


def local_path(raw: str) -> Path | None:
    try:
        return Path(raw) if Path(raw).is_absolute() else resolve_data_path(raw)
    except ValueError:
        return None


def _skill_dir(skill_id: UUID, storage_path: str | None) -> Path | None:
    path = local_path(storage_path) if storage_path else None
    if path is None:
        return None
    target = path.parent if path.suffix else path
    return target if target.name == str(skill_id) else None


def _storage_roots() -> list[tuple[str, Path]]:
    roots = [("uploads", Path(settings.upload_dir)), ("data", Path(settings.data_root))]
    if settings.artifact_storage_backend == "local":
        roots.append(("artifacts", Path(settings.artifact_storage_dir)))
    return roots


def company_dir(root: Path, tenant_id: UUID) -> Path | None:
    """``<root>/tenants/<tenant_id>`` when it is a real directory inside that root."""
    base = (root.resolve() / TENANTS_DIR).resolve()
    target = root.resolve() / TENANTS_DIR / str(tenant_id)
    if target.is_symlink() or not target.is_dir():
        return None
    if not base.is_relative_to(root.resolve()) or target.resolve().parent != base:
        return None
    return target.resolve()


async def company_files(db: AsyncSession, tenant_id: UUID) -> CompanyFiles:
    found = CompanyFiles()
    for name, root in _storage_roots():
        if (path := await run_sync(company_dir, root, tenant_id)) is not None:
            found.company_dirs.append((name, path))
    attachments = (
        await db.execute(
            select(
                MessageAttachment.id,
                MessageAttachment.conversation_id,
                MessageAttachment.storage_path,
            ).where(MessageAttachment.tenant_id == tenant_id)
        )
    ).all()
    by_conversation: dict[UUID, list[str]] = {}
    for row in attachments:
        if (path := local_path(row.storage_path)) is not None:
            found.attachments.append((row.id, path))
        if row.conversation_id is not None:
            by_conversation.setdefault(row.conversation_id, []).append(row.storage_path)
    room_objects = await db.execute(
        select(RoomFileObject.room_id, RoomFileObject.id).where(
            RoomFileObject.tenant_id == tenant_id
        )
    )
    found.room_objects = [(room, obj) for room, obj in room_objects]
    conversations = await db.execute(
        select(Conversation.id, Conversation.user_id).where(Conversation.tenant_id == tenant_id)
    )
    for conversation_id, owner_id in conversations.all():
        paths = tuple(by_conversation.get(conversation_id, ()))
        found.conversations.append(DeletedConversation(conversation_id, owner_id, paths, tenant_id))
    agents = await db.execute(
        select(Agent.id, Agent.image_path, Agent.image_source, Agent.previous_image_path).where(
            Agent.tenant_id == tenant_id
        )
    )
    for agent_id, image_path, image_source, previous_path in agents.all():
        found.agent_dirs.append((f"agent_images/{agent_id}", agent_image_dir() / str(agent_id)))
        found.agent_dirs.append(
            (f"agents/{agent_id}", runtime_data_dir() / "agents" / str(agent_id))
        )
        found.agent_images += await run_sync(
            _referenced_images, agent_id, image_path, image_source, previous_path
        )
    skills = await db.execute(
        select(Skill.id, Skill.storage_path).where(Skill.tenant_id == tenant_id)
    )
    for skill_id, storage_path in skills.all():
        if (path := _skill_dir(skill_id, storage_path)) is not None:
            found.skill_dirs.append((skill_id, path))
    exports = await db.scalars(
        select(TenantExport.storage_path).where(
            TenantExport.tenant_id == tenant_id, TenantExport.storage_path.is_not(None)
        )
    )
    found.exports = [path for raw in exports if raw and (path := local_path(raw)) is not None]
    return found


def _referenced_images(
    agent_id: UUID, image_path: str | None, image_source: str | None, previous: str | None
) -> list[Path]:
    current = resolve_agent_image_path(image_path, agent_id=agent_id, image_source=image_source)
    earlier = resolve_agent_image_path(previous) if previous else None
    return [path.resolve() for path in (current, earlier) if path is not None]


def _unreferenced_image(path: Path, referenced: set[Path]) -> bool:
    image_root = agent_image_dir().resolve()
    canonical = path.resolve()
    relative = canonical.relative_to(image_root) if canonical.is_relative_to(image_root) else None
    if relative is None or len(relative.parts) < 2:
        return False
    if relative.parts[1] == ".previews":
        return True
    name = relative.parts[-1]
    owned_image = len(relative.parts) == 2 and (is_render_name(name) or name.startswith("avatar."))
    return owned_image and canonical not in referenced


def _room_object(path: Path) -> bool:
    """The reserved key space can remain on disk after a storage-root change."""
    return any(
        parent.name == "file-objects" and parent.match(f"{TENANTS_DIR}/*/rooms/*/file-objects")
        for parent in path.parents
    )


def export_entries(files: CompanyFiles) -> Iterator[tuple[str, Path]]:
    """``(archive name, file)`` for every regular file the export carries."""
    for attachment_id, path in files.attachments:
        if not _room_object(path.resolve()):
            yield f"files/attachments/{attachment_id}/{path.name}", path
    roots: list[tuple[str, Path | None]] = [
        (f"files/artifacts/{item.conversation_id}", _artifact_root(item.conversation_id))
        for item in files.conversations
    ]
    roots += [(f"files/{name}", path) for name, path in files.agent_dirs]
    roots += [(f"files/skills/{skill_id}", path) for skill_id, path in files.skill_dirs]
    roots += [(f"files/company/{name}", path) for name, path in files.company_dirs]
    seen = {path.resolve() for _, path in files.attachments}
    referenced = {path.resolve() for path in files.agent_images}
    agent_roots = {f"files/{name}" for name, _ in files.agent_dirs}
    for prefix, root in roots:
        if root is None or not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            canonical = path.resolve()
            if canonical in seen or _room_object(canonical):
                continue
            if prefix in agent_roots and _unreferenced_image(path, referenced):
                continue
            if path.is_file() and not path.is_symlink():
                seen.add(canonical)
                yield f"{prefix}/{path.relative_to(root).as_posix()}", path


def _remove(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            shutil.rmtree(path)
    except OSError:
        logger.warning("tenant purge file delete failed: %s", path, exc_info=True)


def _remove_all(paths: list[Path]) -> None:
    for path in paths:
        _remove(path)


def export_root(tenant_id: UUID) -> Path | None:
    return local_path(f"tenant_exports/{tenant_id}")


async def remove_company_files(files: CompanyFiles, *, tenant_id: UUID) -> None:
    for room_id, object_id in files.room_objects:
        await delete_room_file_object(
            get_object_store(), tenant_id=tenant_id, room_id=room_id, object_id=object_id
        )
    for item in files.conversations:
        await clean_up_files(item)
    paths = [path for _, path in files.attachments]
    paths += [path for _, path in files.agent_dirs]
    paths += [path for _, path in files.skill_dirs]
    paths += files.exports
    await run_sync(_remove_all, paths)
    await run_sync(_remove_company_dirs, files.company_dirs, tenant_id)


def _remove_company_dirs(dirs: list[tuple[str, Path]], tenant_id: UUID) -> None:
    """Re-check each recorded folder (receipt JSON is replayed) before removing it."""
    roots = {root.resolve() for _, root in _storage_roots()}
    for _name, path in dirs:
        root = path.parent.parent
        if root not in roots:
            continue
        if company_dir(root, tenant_id) == path:
            _remove(path)
