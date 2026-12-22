from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import ShieldedAsyncSession
from app.models.agent import Agent
from app.models.builder_session import BuilderSession
from app.services import agent_avatar_gc
from scripts.restore_agent_avatar import restore_agent_avatar
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor

pytestmark = pytest.mark.integration

NOW = datetime.now(UTC)
OLD = NOW - timedelta(days=9)


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"png")
    os.utime(path, (OLD.timestamp(), OLD.timestamp()))
    return path


def _dir(path: Path) -> Path:
    _file(path / "card-r1.png")
    os.utime(path, (OLD.timestamp(), OLD.timestamp()))
    return path


def _exists(path: Path | UUID) -> bool:
    return Path(str(path)).exists()


def _company(lab: RlsLab, tenant_id: UUID, root: Path) -> dict[str, Path | UUID]:
    with lab.admin.begin() as db:
        tenant, org, owner, agent = _actor(db, tenant_id)
        folder = root / str(agent)
        current = _file(folder / f"render-{uuid4()}.png")
        previous = _file(folder / f"render-{uuid4()}.png")
        db.execute(
            sa.update(Agent)
            .where(Agent.id == agent)
            .values(image_path=str(current), previous_image_path=str(previous), image_source="3d")
        )
        sessions = {}
        for status in ("completed", "building"):
            sessions[status] = uuid4()
            db.execute(
                sa.insert(BuilderSession).values(
                    id=sessions[status],
                    tenant_id=tenant,
                    org_id=org,
                    user_id=owner,
                    user_request="r",
                    status=status,
                    updated_at=OLD.replace(tzinfo=None),
                )
            )
    return {
        "agent": agent,
        "tenant": tenant,
        "current": current,
        "previous": previous,
        "stray": _file(folder / f"render-{uuid4()}.png"),
        "finished": _dir(root / "_builder" / str(sessions["completed"])),
        "building": _dir(root / "_builder" / str(sessions["building"])),
    }


async def test_gc_and_restore_on_the_application_role_stay_inside_each_company(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "agents"
    monkeypatch.setattr(settings, "agent_image_dir", str(root))
    with rls_lab() as lab:
        companies = [_company(lab, lab.tenant_a, root), _company(lab, lab.tenant_b, root)]
        orphan = _dir(root / "_builder" / str(uuid4()))
        app = create_async_engine(async_url(lab.app_url), pool_size=2)
        maker = async_sessionmaker(app, class_=ShieldedAsyncSession, expire_on_commit=False)
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        monkeypatch.setattr(agent_avatar_gc, "async_session", maker)
        try:
            removed = await agent_avatar_gc.run_agent_avatar_gc(now=NOW)

            assert removed == 5
            assert not _exists(orphan)
            for company in companies:
                for kept in ("current", "previous", "building"):
                    assert _exists(company[kept]), (company["tenant"], kept)
                for gone in ("stray", "finished"):
                    assert not _exists(company[gone]), (company["tenant"], gone)
            assert await agent_avatar_gc.run_agent_avatar_gc(now=NOW) == 0

            first = companies[0]
            restored = await restore_agent_avatar(UUID(str(first["agent"])), maker=maker)
            assert restored.image_path == str(first["previous"])
            with lab.admin.connect() as db:
                rows = db.execute(
                    sa.select(Agent.id, Agent.image_path, Agent.previous_image_path).where(
                        Agent.id.in_([company["agent"] for company in companies])
                    )
                ).all()
            paths = {row[0]: (row[1], row[2]) for row in rows}
            assert paths[first["agent"]] == (str(first["previous"]), str(first["current"]))
            other = companies[1]
            assert paths[other["agent"]] == (str(other["current"]), str(other["previous"]))
        finally:
            await app.dispose()
