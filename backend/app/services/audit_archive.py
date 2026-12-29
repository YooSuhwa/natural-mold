"""Daily UTC audit files and the last copy made before deleting a company."""

import json
import os
import shutil
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import IO
from uuid import UUID

from anyio.to_thread import run_sync
from sqlalchemy import ColumnElement, and_, delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.models.tenant_purge import TenantPurge
from app.schemas.retention import AUDIT_SETTING, audit_retention_days

_BATCH = 500
_REQUIRED_KEYS = {
    "id",
    "tenant_id",
    "created_at",
    "actor_type",
    "action",
    "target_type",
    "outcome",
    "metadata",
}


def _root() -> Path:
    if settings.audit_archive_dir:
        return Path(settings.audit_archive_dir)
    return Path(__file__).resolve().parents[2] / settings.data_root / "audit-archive"


def _archive_path(company: UUID | None, day: date) -> Path:
    return _root() / str(company or "platform") / f"{day.isoformat()}.jsonl"


def _existing_ids(path: Path) -> set[UUID]:
    if path.parent.is_symlink() or path.is_symlink():
        raise OSError("An audit backup cannot be a symbolic link")
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    if not path.exists():
        return set()
    if not path.is_file():
        raise OSError("Expected an audit backup file")
    keys: set[UUID] = set()
    tenant = None if path.parent.name == "platform" else path.parent.name
    with path.open("rb") as existing:
        for line in existing:
            row = json.loads(line)
            if (
                not line.endswith(b"\n")
                or not isinstance(row, dict)
                or not _REQUIRED_KEYS.issubset(row)
                or row["tenant_id"] != tenant
                or datetime.fromisoformat(row["created_at"]).date().isoformat() != path.stem
            ):
                raise ValueError("Incomplete audit backup or mismatched company or date")
            keys.add(UUID(row["id"]))
    return keys


def _copy_previous(path: Path, target: IO[bytes]) -> None:
    if path.exists():
        with path.open("rb") as existing:
            shutil.copyfileobj(existing, target)


def _append(target: IO[bytes], rows: list[dict[str, object]]) -> None:
    for row in rows:
        encoded = json.dumps(row, default=str, ensure_ascii=False, separators=(",", ":"))
        target.write(encoded.encode("utf-8") + b"\n")


def _publish(target: IO[bytes], path: Path) -> None:
    target.flush()
    os.fsync(target.fileno())
    target.close()
    Path(target.name).replace(path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


async def _store_day(db: AsyncSession, path: Path, ids: list[UUID]) -> None:
    previous = await run_sync(_existing_ids, path)
    missing = [key for key in ids if key not in previous]
    if not missing:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as target:
        try:
            await run_sync(_copy_previous, path, target.file)
            for offset in range(0, len(missing), _BATCH):
                batch = missing[offset : offset + _BATCH]
                result = await db.execute(
                    select(AuditEvent.__table__)
                    .where(AuditEvent.id.in_(batch))
                    .order_by(AuditEvent.created_at, AuditEvent.id)
                )
                rows = [dict(row) for row in result.mappings()]
                if len(rows) != len(batch):
                    raise RuntimeError("Audit rows changed during backup; retry before cleanup")
                await run_sync(_append, target.file, rows)
            await run_sync(_publish, target.file, path)
        finally:
            await run_sync(lambda: Path(target.name).unlink(missing_ok=True))


async def _days(
    db: AsyncSession, where: ColumnElement[bool]
) -> AsyncIterator[tuple[Path, list[UUID]]]:
    event = AuditEvent
    records = await db.stream(
        select(event.tenant_id, event.created_at, event.id)
        .where(where)
        .order_by(event.tenant_id, event.created_at, event.id)
        .execution_options(yield_per=_BATCH)
    )
    group: tuple[UUID | None, date] | None = None
    ids: list[UUID] = []
    try:
        async for company, created, key in records:
            current = (company, created.date())
            if group is not None and current != group:
                yield _archive_path(*group), ids
                ids = []
            group = current
            ids.append(key)
        if group is not None:
            yield _archive_path(*group), ids
    finally:
        await records.close()


async def _lock_archive(db: AsyncSession) -> None:
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('moldy.audit_archive'))"))


async def _copy(db: AsyncSession, where: ColumnElement[bool]) -> int:
    await _lock_archive(db)
    total = 0
    async for path, ids in _days(db, where):
        await _store_day(db, path, ids)
        total += len(ids)
    return total


async def archive_through_yesterday(db: AsyncSession, now: datetime) -> datetime:
    before = datetime.combine(now.astimezone(UTC).date(), datetime.min.time())
    await _copy(db, AuditEvent.created_at < before)
    return before


def _store_retention(tenant_id: UUID, days: int) -> None:
    folder = _root() / str(tenant_id)
    if folder.is_symlink():
        raise OSError("An audit backup cannot be a symbolic link")
    if not folder.is_dir():
        return
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as target:
        try:
            _append(target.file, [{"tenant_id": tenant_id, AUDIT_SETTING: days}])
            _publish(target.file, folder / "retention.json")
        finally:
            Path(target.name).unlink(missing_ok=True)


async def archive_and_purge_company(db: AsyncSession, tenant_id: UUID, days: int) -> int:
    where = or_(
        AuditEvent.tenant_id == tenant_id,
        and_(
            AuditEvent.tenant_id.is_(None),
            AuditEvent.target_type == "tenant",
            AuditEvent.target_id == str(tenant_id),
        ),
    )
    copied = await _copy(db, where)
    await run_sync(_store_retention, tenant_id, days)
    if db.get_bind().dialect.name == "sqlite":
        result = await db.execute(delete(AuditEvent).where(where))
        removed = int(getattr(result, "rowcount", 0))
    else:
        removed = await db.scalar(
            text("SELECT public.purge_deleted_tenant_audit(:tenant)"), {"tenant": tenant_id}
        )
    if removed != copied:
        raise RuntimeError("Audit rows changed or company deletion is not due; retry the purge")
    return copied


def _prune(root: Path, policies: dict[UUID, int], purged: set[UUID], today: date) -> None:
    for company, days in policies.items():
        folder = root / str(company)
        if folder.is_symlink() or not folder.is_dir():
            continue
        cutoff = today - timedelta(days=days)
        for path in folder.glob("????-??-??.jsonl"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                day = date.fromisoformat(path.stem)
            except ValueError:
                continue
            if day < cutoff and day.isoformat() == path.stem:
                path.unlink(missing_ok=True)
        if company in purged and not any(folder.glob("*.jsonl")):
            (folder / "retention.json").unlink(missing_ok=True)


async def expire_backups(db: AsyncSession, now: datetime) -> None:
    await _lock_archive(db)
    live = await db.execute(select(Tenant.id, Tenant.settings))
    policies = {key: audit_retention_days(values) for key, values in live}
    receipts = await db.execute(select(TenantPurge.tenant_id, TenantPurge.cleanup))
    purged: set[UUID] = set()
    for key, values in receipts:
        if key not in policies and AUDIT_SETTING in values:
            policies[key] = audit_retention_days(values)
            purged.add(key)
    await run_sync(_prune, _root(), policies, purged, now.astimezone(UTC).date())
