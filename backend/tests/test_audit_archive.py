import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import IO
from uuid import UUID, uuid4

import anyio
import pytest
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler
from app.config import settings
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.models.tenant_purge import TenantPurge
from app.services.platform.tenant_purge_job import run_tenant_purge_job
from app.services.retention.job import run_audit_archive, run_retention_sweep
from tests.authz.e08_support import exists
from tests.conftest import TestSession

NOW = datetime(2026, 12, 16, 19, 12, tzinfo=UTC)


def _company(days: int) -> Tenant:
    key = uuid4()
    return Tenant(
        id=key,
        name="Company",
        slug=key.hex,
        secrets_namespace=key.hex,
        settings={"audit_retention_days": days},
    )


def _event(company: Tenant | None, days: int, *, target: UUID | None = None) -> AuditEvent:
    return AuditEvent(
        id=uuid4(),
        tenant_id=company.id if company else None,
        actor_type="system",
        action="tenant.update",
        outcome="success",
        target_type="tenant",
        target_id=str(target) if target else None,
        created_at=(NOW - timedelta(days=days)).replace(tzinfo=None),
        event_metadata={"label": "회사의 변경 이력"},
    )


def _path(root: Path, event: AuditEvent) -> Path:
    return root / str(event.tenant_id or "platform") / f"{event.created_at.date()}.jsonl"


def _ids(path: Path) -> list[UUID]:
    return [UUID(json.loads(line)["id"]) for line in path.read_text().splitlines()]


@pytest.fixture
def archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "archive"
    monkeypatch.setattr(settings, "audit_archive_dir", str(folder))
    return folder


async def test_backup_works_without_turning_on_conversation_deletion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = AsyncIOScheduler(jobstores={"default": MemoryJobStore()})
    jobs.start()
    monkeypatch.setattr(scheduler, "get_scheduler", lambda: jobs)
    try:
        monkeypatch.setattr(settings, "retention_sweep_enabled", False)
        scheduler.register_retention_sweep_job()
        assert jobs.get_job("retention_sweep") is None
        assert jobs.get_job("audit_archive") is not None
        monkeypatch.setattr(settings, "retention_sweep_enabled", True)
        scheduler.register_retention_sweep_job()
        assert jobs.get_job("retention_sweep") is not None
        assert jobs.get_job("audit_archive") is None
    finally:
        jobs.shutdown(wait=False)


async def test_persisted_cleanup_job_respects_disabled_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.retention import job

    async def unwanted_cleanup(**_kwargs: object) -> None:
        pytest.fail("A stored retention job must not remove rows when disabled")

    monkeypatch.setattr(settings, "retention_sweep_enabled", False)
    monkeypatch.setattr(job, "run_retention_sweep", unwanted_cleanup)
    await scheduler.retention_sweep_run()


async def test_backup_by_company_and_utc_day_survives_retries_and_late_rows(
    db: AsyncSession, archive: Path
) -> None:
    first, second = _company(90), _company(180)
    db.add_all([first, second])
    await db.flush()
    past, current, other = _event(first, 1), _event(first, 0), _event(second, 1)
    platform = _event(None, 3651)
    db.add_all([past, current, other, platform])
    await db.commit()
    await run_retention_sweep(maker=TestSession, now=NOW)
    path = _path(archive, past)
    assert _ids(path) == [past.id]
    assert json.loads(path.read_text())["metadata"] == past.event_metadata
    assert path.stat().st_mode & 0o077 == 0
    assert not _path(archive, current).exists()
    assert _ids(_path(archive, other)) == [other.id]
    assert _ids(_path(archive, platform)) == [platform.id]
    assert await exists(AuditEvent, platform.id)
    late = _event(first, 1)
    db.add(late)
    await db.commit()
    await run_retention_sweep(maker=TestSession, now=NOW)
    assert sorted(_ids(path)) == sorted([past.id, late.id])
    before = path.stat().st_ino
    await run_retention_sweep(maker=TestSession, now=NOW + timedelta(days=1))
    assert path.stat().st_ino == before
    assert _ids(_path(archive, current)) == [current.id]


async def test_expiry_drops_only_company_files_past_their_complete_utc_day(
    db: AsyncSession, archive: Path
) -> None:
    short, long = _company(90), _company(180)
    db.add_all([short, long])
    await db.flush()
    expired, kept, platform = _event(short, 1), _event(long, 1), _event(None, 1)
    db.add_all([expired, kept, platform])
    await db.commit()
    await run_retention_sweep(maker=TestSession, now=NOW)
    path = _path(archive, expired)
    assert path.exists()
    await run_retention_sweep(maker=TestSession, now=NOW + timedelta(days=89))
    assert path.exists()
    await run_retention_sweep(maker=TestSession, now=NOW + timedelta(days=90))
    assert not path.exists()
    assert not await exists(AuditEvent, expired.id)
    assert _ids(_path(archive, kept)) == [kept.id]
    assert _ids(_path(archive, platform)) == [platform.id]


async def test_copy_failure_stops_purging_until_retry(db: AsyncSession, archive: Path) -> None:
    company = _company(90)
    db.add(company)
    await db.flush()
    old, platform = _event(company, 92), _event(None, 1)
    db.add_all([old, platform])
    await db.commit()
    await anyio.Path(archive).mkdir()
    failed = anyio.Path(archive) / "platform"
    await failed.write_text("not a directory")
    with pytest.raises(FileExistsError):
        await run_retention_sweep(maker=TestSession, now=NOW)
    assert await exists(AuditEvent, old.id)
    await failed.unlink()
    await run_retention_sweep(maker=TestSession, now=NOW)
    assert not await exists(AuditEvent, old.id)
    assert _ids(_path(archive, platform)) == [platform.id]


async def test_failed_publication_keeps_the_previous_backup_and_stops_cleanup(
    db: AsyncSession, archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import audit_archive

    company = _company(90)
    db.add(company)
    await db.flush()
    initial, late, expired = _event(company, 1), _event(company, 1), _event(company, 91)
    db.add(initial)
    await db.commit()
    await run_audit_archive(maker=TestSession, now=NOW)
    path = _path(archive, initial)
    previous = path.read_bytes()
    db.add_all([late, expired])
    await db.commit()
    publish = audit_archive._publish

    def unavailable(target: IO[bytes], destination: Path) -> None:
        if destination == path:
            raise OSError("archive device unavailable")
        publish(target, destination)

    with monkeypatch.context() as failure:
        failure.setattr(audit_archive, "_publish", unavailable)
        with pytest.raises(OSError, match="archive device unavailable"):
            await run_retention_sweep(maker=TestSession, now=NOW)
    assert path.read_bytes() == previous
    assert await exists(AuditEvent, expired.id)
    assert await exists(AuditEvent, late.id)
    await run_retention_sweep(maker=TestSession, now=NOW)
    assert sorted(_ids(path)) == sorted([initial.id, late.id])
    assert not await exists(AuditEvent, expired.id)


@pytest.mark.parametrize(
    ("stored", "days"),
    [(None, 365), ("90", 365), (89, 365), (3651, 365), (90, 90), (3650, 3650)],
)
async def test_database_and_backup_expiry_use_the_same_utc_retention_policy(
    db: AsyncSession, archive: Path, stored: int | str | None, days: int
) -> None:
    company = _company(days)
    company.settings = {} if stored is None else {"audit_retention_days": stored}
    db.add(company)
    await db.flush()
    older, boundary, today = _event(company, days + 1), _event(company, days), _event(company, 0)
    db.add_all([older, boundary, today])
    await db.commit()
    seoul = NOW.astimezone(timezone(timedelta(hours=9)))
    await run_retention_sweep(maker=TestSession, now=seoul)
    assert await exists(AuditEvent, boundary.id)
    assert not await exists(AuditEvent, older.id)
    assert _ids(_path(archive, boundary)) == [boundary.id]
    assert not _path(archive, older).exists()
    assert not _path(archive, today).exists()
    await run_retention_sweep(maker=TestSession, now=seoul + timedelta(days=1))
    assert not await exists(AuditEvent, boundary.id)
    assert not _path(archive, boundary).exists()
    assert _ids(_path(archive, today)) == [today.id]


async def test_incomplete_backup_cannot_stand_in_for_an_expired_row(
    db: AsyncSession, archive: Path
) -> None:
    company = _company(90)
    db.add(company)
    await db.flush()
    old = _event(company, 92)
    db.add(old)
    await db.commit()
    path = anyio.Path(_path(archive, old))
    await path.parent.mkdir(parents=True)
    await path.write_text(json.dumps({"id": str(old.id)}) + "\n")
    with pytest.raises(ValueError, match="Incomplete audit backup"):
        await run_retention_sweep(maker=TestSession, now=NOW)
    assert await exists(AuditEvent, old.id)
    await path.unlink()
    await run_retention_sweep(maker=TestSession, now=NOW)
    assert not await exists(AuditEvent, old.id)


async def test_company_purge_archives_today_and_uses_retention_from_receipt(
    db: AsyncSession, archive: Path
) -> None:
    company = _company(97)
    company.status = "deletion_scheduled"
    company.deletion_due_at = NOW - timedelta(days=1)
    key = company.id
    db.add(company)
    await db.flush()
    today = _event(company, 0)
    targeted, unrelated = _event(None, 0, target=key), _event(None, 0)
    db.add_all([today, targeted, unrelated])
    await db.commit()
    await anyio.Path(archive).write_text("unavailable")
    assert not await run_tenant_purge_job(maker=TestSession, now=NOW)
    assert await exists(Tenant, key)
    assert await exists(AuditEvent, today.id)
    assert await exists(AuditEvent, targeted.id)
    await anyio.Path(archive).unlink()
    result = await run_tenant_purge_job(maker=TestSession, now=NOW)
    assert any(success.tenant_id == key for success in result)
    assert not await exists(Tenant, key)
    assert not await exists(AuditEvent, targeted.id)
    assert await exists(AuditEvent, unrelated.id)
    path = _path(archive, today)
    assert _ids(path) == [today.id]
    policy = path.with_name("retention.json")
    assert json.loads(policy.read_text()) == {"tenant_id": str(key), "audit_retention_days": 97}
    assert policy.stat().st_mode & 0o077 == 0
    assert targeted.id in _ids(_path(archive, targeted))
    async with TestSession() as read:
        receipt = await read.get_one(TenantPurge, key)
        assert receipt.cleanup["audit_retention_days"] == 97
        assert await read.scalar(select(AuditEvent.id).where(AuditEvent.action == "tenant.deleted"))
    await run_retention_sweep(maker=TestSession, now=NOW + timedelta(days=97))
    assert path.exists()
    await run_retention_sweep(maker=TestSession, now=NOW + timedelta(days=98))
    assert not path.exists()
    assert not policy.exists()
    assert targeted.id in _ids(_path(archive, targeted))


async def test_disabled_retention_still_copies_to_the_data_root_and_never_deletes_rows(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "audit_archive_dir", "")
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "retention_sweep_enabled", False)
    company = _company(90)
    db.add(company)
    await db.flush()
    old, recent = _event(company, 300), _event(company, 2)
    db.add_all([old, recent])
    await db.commit()
    root = tmp_path / "audit-archive"
    path = _path(root, recent)

    async def lost_leadership() -> bool:
        return False

    await run_audit_archive(maker=TestSession, now=NOW, still_leader=lost_leadership)
    assert not path.exists()
    await run_audit_archive(maker=TestSession, now=NOW)
    assert _ids(path) == [recent.id]
    assert not _path(root, old).exists()
    assert await exists(AuditEvent, old.id)
    assert await exists(AuditEvent, recent.id)
