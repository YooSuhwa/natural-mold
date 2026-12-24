import asyncio
import collections
import os
import shutil
import subprocess
import time
import uuid

import pytest
import uvloop
from sqlalchemy import select, update

from app.config import settings
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from app.models.skill_intake import PlatformSkillInspection, SkillCatalogVerdict
from app.skills.intake import catalog, scanner
from app.skills.intake.evidence import now
from tests.test_template_skill_auto_install import _seed_marketplace


@pytest.fixture(scope="session")
def event_loop_policy():
    if os.environ.get("SCAN_LOOP") == "uvloop":
        return uvloop.EventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


@pytest.mark.real_deadlines
@pytest.mark.timeout(0)
@pytest.mark.skipif("SCAN_SECONDS" not in os.environ, reason="diagnosis")
async def test_many(db, tmp_path, monkeypatch):
    who = f"{os.environ.get('SCAN_LOOP', 'asyncio')}-{os.getpid()}"
    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "skill_inspector_image", os.environ["SCAN_IMAGE"])
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(bytes=os.urandom(16), version=4))
    slugs = dict(
        (
            await db.execute(
                select(MarketplaceVersion.id, MarketplaceItem.slug).join(
                    MarketplaceItem, MarketplaceVersion.item_id == MarketplaceItem.id
                )
            )
        ).all()
    )
    print(who, type(asyncio.get_running_loop()).__module__, sorted(slugs.values()), flush=True)
    seen: dict = {}
    real_bounded, real_normalize = scanner._bounded, scanner.normalize

    async def bounded(stream, limit):
        data = await real_bounded(stream, limit)
        seen["stdout" if limit == scanner.LIMIT else "stderr"] = data
        return data

    def normalize(raw, code, local):
        seen["code"] = code
        try:
            return real_normalize(raw, code, local)
        except Exception as error:
            seen["error"] = repr(error)
            raise

    monkeypatch.setattr(scanner, "_bounded", bounded)
    monkeypatch.setattr(scanner, "normalize", normalize)
    times, held = collections.defaultdict(list), 0
    end = time.monotonic() + float(os.environ["SCAN_SECONDS"])
    while time.monotonic() < end:
        await db.execute(update(SkillCatalogVerdict).values(expires_at=now()))
        await db.commit()
        while True:
            seen.clear()
            begun = time.monotonic()
            if not await catalog.inspect_next(db):
                break
            took = time.monotonic() - begun
            last = (
                await db.execute(
                    select(PlatformSkillInspection, SkillCatalogVerdict.status)
                    .join(
                        SkillCatalogVerdict,
                        SkillCatalogVerdict.inspection_id == PlatformSkillInspection.id,
                    )
                    .order_by(SkillCatalogVerdict.expires_at.desc())
                )
            ).all()
            for row, status in last:
                if status != "eligible" or not row.report.get("complete"):
                    held += 1
                    print(
                        "HELD", who, slugs[row.version_id], status, f"{took:.1f} s",
                        {k: row.report.get(k) for k in ("reason", "missing_checks", "coverage")},
                        {k: v if k in ("code", "error") else v[-1500:] for k, v in seen.items()},
                        flush=True,
                    )
                    if not shutil.which("journalctl"):
                        continue
                    journal = subprocess.run(
                        ["journalctl", "-u", "docker", "-u", "containerd", "--since", "-90s", "--no-pager"],
                        capture_output=True, text=True, check=False,
                    )
                    print("JOURNAL", journal.stdout[-6000:], journal.stderr[-500:], flush=True)
                    await db.execute(
                        update(SkillCatalogVerdict)
                        .where(SkillCatalogVerdict.version_id == row.version_id)
                        .values(status="eligible")
                    )
                    await db.commit()
            times[slugs[max(last, key=lambda item: item[0].created_at)[0].version_id]].append(took)
    total = sum(map(len, times.values()))
    print("DONE", who, total, "inspections", held, "held", flush=True)
    for slug, took in sorted(times.items()):
        print("  ", who, slug, len(took), f"{min(took):.1f}-{max(took):.1f} s", flush=True)
