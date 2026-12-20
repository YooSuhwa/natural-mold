from __future__ import annotations

import logging
import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from anyio.to_thread import run_sync
from sqlalchemy import select, union

from app.database import SessionTenant, async_session, platform_session, tenant_session
from app.models.agent import Agent
from app.models.builder_session import BuilderSession
from app.schemas.builder import BuilderStatus
from app.services.agent_image_paths import (
    agent_image_dir,
    is_render_name,
    resolve_agent_image_path,
)
from app.services.image_preview import preview_file_name

logger = logging.getLogger(__name__)

FILE_GRACE = timedelta(hours=24)
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_TEMP_NAME = re.compile(rf"\.(?:upload|builder)-{_UUID}\.tmp")
FINISHED_BUILDER_RETENTION = timedelta(days=7)
_FINISHED = (BuilderStatus.COMPLETED.value, BuilderStatus.FAILED.value)


def _older_than(path: Path, cutoff: datetime) -> bool:
    try:
        changed = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except FileNotFoundError:
        return False
    return changed < cutoff


def _remove(path: Path) -> bool:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
        return True
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
        return True
    return False


def _sweepable(name: str) -> bool:
    return is_render_name(name) or _TEMP_NAME.fullmatch(name) is not None


def _referenced(agent_id: UUID, image_path: str | None, previous: str | None) -> set[Path]:
    paths = (
        resolve_agent_image_path(image_path, agent_id=agent_id),
        resolve_agent_image_path(previous) if previous else None,
    )
    return {path.resolve() for path in paths if path is not None}


def _sweep_agent_dir(
    agent_id: UUID, image_path: str | None, previous: str | None, cutoff: datetime
) -> int:
    directory = agent_image_dir() / str(agent_id)
    if directory.is_symlink() or not directory.is_dir():
        return 0
    referenced = _referenced(agent_id, image_path, previous)
    removed = 0
    for candidate in directory.iterdir():
        if not _sweepable(candidate.name) or candidate.is_symlink():
            continue
        if candidate.resolve() in referenced or not _older_than(candidate, cutoff):
            continue
        removed += _remove(candidate)
    previews = directory / ".previews"
    if previews.is_symlink() or not previews.is_dir():
        return removed
    cache_name = f"agent-{agent_id}"
    kept = {preview_file_name(path, cache_name) for path in referenced if path.is_file()}
    for preview in previews.iterdir():
        if preview.name in kept or not _older_than(preview, cutoff):
            continue
        removed += _remove(preview)
    return removed


def _builder_root() -> Path:
    return agent_image_dir() / "_builder"


def _builder_dirs() -> list[Path]:
    root = _builder_root()
    if root.is_symlink() or not root.is_dir():
        return []
    return sorted(path for path in root.iterdir() if path.is_dir() and not path.is_symlink())


def _remove_builder_dir(session_id: UUID) -> int:
    target = _builder_root() / str(session_id)
    if target.is_symlink() or not target.is_dir():
        return 0
    return int(_remove(target))


def _session_id(path: Path) -> UUID | None:
    try:
        return UUID(path.name)
    except ValueError:
        return None


async def _company_ids() -> list[UUID]:
    async with platform_session("agent_avatar_gc", maker=async_session) as db:
        query = union(
            select(Agent.tenant_id).where(Agent.tenant_id.is_not(None)),
            select(BuilderSession.tenant_id),
        )
        return sorted({row[0] for row in (await db.execute(query)).all() if row[0] is not None})


async def _sweep_company(tenant_id: UUID, now: datetime) -> int:
    removed = 0
    async with tenant_session(SessionTenant(tenant_id), maker=async_session) as db:
        agents = (
            await db.execute(
                select(Agent.id, Agent.image_path, Agent.previous_image_path).where(
                    Agent.tenant_id == tenant_id
                )
            )
        ).all()
        finished = list(
            await db.scalars(
                select(BuilderSession.id).where(
                    BuilderSession.tenant_id == tenant_id,
                    BuilderSession.status.in_(_FINISHED),
                    BuilderSession.updated_at
                    < (now - FINISHED_BUILDER_RETENTION).replace(tzinfo=None),
                )
            )
        )
    cutoff = now - FILE_GRACE
    for agent_id, image_path, previous in agents:
        removed += await run_sync(_sweep_agent_dir, agent_id, image_path, previous, cutoff)
    for session_id in finished:
        removed += await run_sync(_remove_builder_dir, session_id)
    return removed


async def _sweep_orphan_builder_dirs(now: datetime) -> int:
    cutoff = now - FILE_GRACE
    candidates = [
        (path, session_id)
        for path in await run_sync(_builder_dirs)
        if (session_id := _session_id(path)) is not None and _older_than(path, cutoff)
    ]
    if not candidates:
        return 0
    async with platform_session("agent_avatar_gc", maker=async_session) as db:
        known = set(
            await db.scalars(
                select(BuilderSession.id).where(
                    BuilderSession.id.in_([session_id for _, session_id in candidates])
                )
            )
        )
    removed = 0
    for _, session_id in candidates:
        if session_id not in known:
            removed += await run_sync(_remove_builder_dir, session_id)
    return removed


async def run_agent_avatar_gc(*, now: datetime | None = None) -> int:
    moment = now or datetime.now(UTC)
    removed = 0
    for tenant_id in await _company_ids():
        try:
            removed += await _sweep_company(tenant_id, moment)
        except Exception:
            logger.exception("Agent avatar GC failed for company %s; will retry", tenant_id)
    removed += await _sweep_orphan_builder_dirs(moment)
    return removed
