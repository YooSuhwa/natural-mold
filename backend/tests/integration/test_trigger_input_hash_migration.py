import asyncio
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session

from alembic import command
from app.config import settings
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.services.trigger_schedule_service import start_trigger_run
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor

pytestmark = pytest.mark.integration

BEFORE = "gw05_tool_limits"
TARGET = "g00_trigger_input_hash"
HISTORY = "지난주 재고를 정리해 줘.\n  반품은 제외해 줘."
ORIGINAL = "이번 주 재고를 정리해 줘.\n  담당자 이름도 포함해 줘."
ADMITTED = "이번 주 재고를 정리해 줘.\n  [가림]"


def _head(lab: RlsLab) -> str:
    [revision] = ScriptDirectory.from_config(alembic_config(lab.admin_url)).get_heads()
    return revision


def _schedule(db: sa.Connection, tenant: UUID) -> tuple[UUID, UUID, UUID]:
    _, org, owner, agent = _actor(db, tenant)
    schedule = uuid4()
    db.execute(
        sa.insert(AgentTrigger).values(
            id=schedule,
            tenant_id=tenant,
            org_id=org,
            user_id=owner,
            agent_id=agent,
            name="주간 재고",
            trigger_type="interval",
            schedule_config={"interval_minutes": 60},
            input_message=ORIGINAL,
        )
    )
    return schedule, agent, owner


async def _start(lab: RlsLab, schedule: UUID) -> UUID:
    engine = create_async_engine(async_url(lab.admin_url))
    try:
        async with AsyncSession(engine) as db:
            trigger = await db.get_one(AgentTrigger, schedule)
            run = await start_trigger_run(db, trigger, admitted_message=ADMITTED)
            run_id = run.id
            await db.commit()
            return run_id
    finally:
        await engine.dispose()


def _assert_current(lab: RlsLab, revision: str, schedule: UUID, run_id: UUID) -> None:
    with Session(lab.admin) as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == revision
        assert db.get_one(AgentTrigger, schedule).input_message == ORIGINAL
        current = db.get_one(AgentTriggerRun, run_id)
        assert current.trigger_id == schedule and current.tenant_id == lab.tenant_a
        assert current.source == "scheduled" and current.status == "queued"
        assert current.input_message == ADMITTED
        assert current.input_sha256 == sha256(ORIGINAL.encode("utf-8")).hexdigest()


def test_trigger_input_upgrade_keeps_old_text_without_inventing_a_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        old_id = uuid4()
        with lab.admin.begin() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == BEFORE
            schedule, agent, owner = _schedule(db, lab.tenant_a)
            runs = sa.Table(
                "agent_trigger_runs", sa.MetaData(), autoload_with=db, resolve_fks=False
            )
            assert "input_sha256" not in runs.c
            stamp = datetime.now(UTC).replace(tzinfo=None)
            db.execute(
                runs.insert().values(
                    id=old_id,
                    trigger_id=schedule,
                    tenant_id=lab.tenant_a,
                    agent_id=agent,
                    user_id=owner,
                    trigger_name_snapshot="이전 재고",
                    source="scheduled",
                    status="success",
                    input_message=HISTORY,
                    started_at=stamp,
                    finished_at=stamp,
                    created_at=stamp,
                )
            )
            previous = sa.select(runs).where(runs.c.id == old_id)
            snapshot = db.execute(previous).mappings().one()
            assert snapshot["input_message"] == HISTORY

        def assert_history_preserved() -> None:
            with lab.admin.connect() as db:
                assert db.execute(previous).mappings().one() == snapshot
                digest = sa.select(AgentTriggerRun.input_sha256).where(AgentTriggerRun.id == old_id)
                assert db.execute(digest).scalar_one() is None

        command.upgrade(config, TARGET)
        assert_history_preserved()
        current_id = asyncio.run(_start(lab, schedule))
        _assert_current(lab, TARGET, schedule, current_id)

        command.upgrade(config, "head")
        assert_history_preserved()
        _assert_current(lab, _head(lab), schedule, current_id)


def test_fresh_database_supports_original_digest_and_admitted_text_at_head() -> None:
    with rls_lab(revision="head", from_base=True) as lab:
        with lab.admin.begin() as db:
            runs = sa.Table(
                "agent_trigger_runs", sa.MetaData(), autoload_with=db, resolve_fks=False
            )
            assert runs.c.input_sha256.nullable
            digest_type = runs.c.input_sha256.type
            assert isinstance(digest_type, sa.String)
            assert digest_type.length == 64
            schedule, _, _ = _schedule(db, lab.tenant_a)
        current_id = asyncio.run(_start(lab, schedule))
        _assert_current(lab, _head(lab), schedule, current_id)
