from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from app import scheduler, scheduler_runtime
from app.agent_runtime.personal_sandbox_document import BUNDLED_DOCUMENT_HASHES
from app.config import settings
from app.models.marketplace import MarketplaceItem
from app.models.skill_intake import PlatformSkillInspection, SkillCatalogVerdict
from app.scheduler_job_ids import LeaderSchedulerJobId
from app.skills.intake import catalog, scanner
from scripts import inspect_e2e_catalog
from tests.skill_intake.test_workflow import safe
from tests.test_template_skill_auto_install import _seed_marketplace


async def test_first_run_is_immediate_and_leader_only(monkeypatch):
    jobs = AsyncIOScheduler(jobstores={"default": MemoryJobStore()})
    jobs.start(paused=True)
    monkeypatch.setattr(scheduler, "get_scheduler", lambda: jobs)
    check = AsyncMock()
    monkeypatch.setattr(scheduler_runtime, "inspect_skill_catalog", check)
    try:
        scheduler.register_skill_catalog_job()
        scheduler.register_skill_catalog_job()
        (job,) = jobs.get_jobs()
        assert job.func is scheduler_runtime.run_leader_scheduler_job
        assert job.args == (LeaderSchedulerJobId.SKILL_CATALOG,)
        assert job.max_instances == 1 and job.coalesce
        assert job.next_run_time <= datetime.now(UTC)
        monkeypatch.setattr(
            scheduler_runtime, "scheduler_leader_is_healthy", AsyncMock(return_value=False)
        )
        await job.func(*job.args)
        check.assert_not_awaited()
        monkeypatch.setattr(
            scheduler_runtime, "scheduler_leader_is_healthy", AsyncMock(return_value=True)
        )
        await job.func(*job.args)
        check.assert_awaited_once()
    finally:
        jobs.shutdown(wait=False)


async def test_offline_batch_held_until_retry_and_off_preserves_verdict(db, tmp_path, monkeypatch):
    from tests.sqlite_test_engine import TestSession

    monkeypatch.setattr(scheduler, "async_session", TestSession)
    monkeypatch.setattr(scheduler, "scheduler_leader_is_healthy", AsyncMock(return_value=True))
    await _seed_marketplace(db, tmp_path, monkeypatch)
    for item in await db.scalars(select(MarketplaceItem)):
        if item.slug not in BUNDLED_DOCUMENT_HASHES:
            item.status = "draft"
    await db.commit()
    scan = AsyncMock(side_effect=safe)
    monkeypatch.setattr(scanner, "scan", scan)
    monkeypatch.setattr(settings, "skill_inspector_image", "")
    assert await scheduler.inspect_skill_catalog() == 0
    scan.assert_not_awaited()
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "c" * 64)
    scan.side_effect = OSError("offline")
    assert await scheduler.inspect_skill_catalog() == 3
    prior = (await db.scalars(select(SkillCatalogVerdict))).all()
    assert prior and all(v.status == "held" for v in prior)
    attempts = scan.await_count
    assert await scheduler.inspect_skill_catalog() == 0
    assert scan.await_count == attempts
    for row in prior:
        row.expires_at = datetime.now(UTC) + timedelta(minutes=59)
    await db.commit()
    scan.side_effect = safe
    assert await scheduler.inspect_skill_catalog() == len(prior)
    assert await scheduler.inspect_skill_catalog() == 0
    db.expire_all()
    current = (await db.scalars(select(SkillCatalogVerdict))).all()
    assert all(v.status == "eligible" for v in current)
    for item in current:
        assert await catalog.require_original(db, item.version_id) == str(item.inspection_id)
    assert len((await db.scalars(select(PlatformSkillInspection))).all()) == len(current) * 2
    monkeypatch.setattr(settings, "skill_inspector_image", "")
    assert await scheduler.inspect_skill_catalog() == 0
    assert scan.await_count == 6


async def test_lost_leadership_or_newer_verdict_prevents_stale_publish(db, tmp_path, monkeypatch):
    from tests.sqlite_test_engine import TestSession

    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "c" * 64)
    monkeypatch.setattr(scanner, "scan", safe)
    assert not await catalog.inspect_next(db, still_leader=AsyncMock(return_value=False))
    assert not (await db.scalars(select(PlatformSkillInspection))).all()
    await db.commit()

    async def slow_failure(*args):
        monkeypatch.setattr(scanner, "scan", safe)
        async with TestSession() as successor:
            assert await catalog.inspect_next(successor)
        raise OSError("offline")

    monkeypatch.setattr(scanner, "scan", slow_failure)
    assert not await catalog.inspect_next(db)
    result = (await db.scalars(select(SkillCatalogVerdict))).one()
    assert result.status == "eligible"
    assert (await db.scalars(select(PlatformSkillInspection))).one().id == result.inspection_id


async def test_e2e_setup_names_a_skill_that_was_held_and_says_why(db, tmp_path, monkeypatch):
    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "c" * 64)

    async def scan(root, profile):
        report = await safe(root, profile)
        if "name: patent-hwpx-generator" in (root / "SKILL.md").read_text():
            report.update(complete=False, missing_checks=["partial_coverage"])
        return report

    monkeypatch.setattr(scanner, "scan", scan)
    with pytest.raises(RuntimeError, match="patent-hwpx-generator cannot be .*partial_coverage"):
        await inspect_e2e_catalog.inspect(db)


async def test_e2e_setup_names_a_skill_that_nobody_inspected(db, tmp_path, monkeypatch):
    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(catalog, "inspect_next", AsyncMock(return_value=False))
    with pytest.raises(RuntimeError, match="-.* cannot be used: never inspected"):
        await inspect_e2e_catalog.inspect(db)


async def test_e2e_setup_goes_on_when_the_app_inspects_a_skill_first(db, tmp_path, monkeypatch):
    from tests.sqlite_test_engine import TestSession

    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "c" * 64)

    async def overtaken(root, profile):
        monkeypatch.setattr(scanner, "scan", safe)
        async with TestSession() as app_session:
            assert await catalog.inspect_next(app_session)
        return await safe(root, profile)

    monkeypatch.setattr(scanner, "scan", overtaken)
    await inspect_e2e_catalog.inspect(db)
    verdicts = (await db.scalars(select(SkillCatalogVerdict))).all()
    assert {verdict.status for verdict in verdicts} == {"eligible"}
