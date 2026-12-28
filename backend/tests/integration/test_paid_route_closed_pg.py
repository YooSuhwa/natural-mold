"""The upgrade waits for the last paid evaluation of the path that it closes."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from app.models.execution_contract import Attempt
from app.models.skill import Skill
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet
from app.skills.intake import evaluation_send
from tests.authz.head_template_database import BACKEND, alembic_config
from tests.authz.i06_rls_lab import RlsLab, rls_lab
from tests.authz.test_goal_rls_integration import _actor
from tests.conftest import TestSession
from tests.integration.test_skill_evaluation_workers_pg import Lane
from tests.integration.test_skill_evaluation_workers_pg import lane as lane

TARGET = "p01_paid_route_closed"


def _predecessor() -> str:
    script = ScriptDirectory(str(BACKEND / "alembic"))
    revision = script.get_revision(TARGET)
    assert revision and isinstance(revision.down_revision, str)
    return revision.down_revision


BEFORE = _predecessor()
UNFINISHED = ("queued", "running", "grading")
FINISHED = ("completed", "failed", "cancelled")


def paid(kind: str, path: str | None) -> dict[str, Any]:
    quote = {"kind": kind, "prompt": "independent-5"}
    return {"v": 2, "quote": quote if path is None else {**quote, "send_path": path}}


@dataclass(frozen=True)
class Upgrade:
    """An installation of the previous version that is about to be upgraded."""

    lab: RlsLab
    owner: dict[str, UUID]

    def add(self, status: str, config: dict[str, Any] | None, *, kind: str = "answer") -> UUID:
        run = uuid4()
        with self.lab.admin.begin() as db:
            db.execute(
                sa.insert(Run).values(
                    id=run,
                    kind=kind,
                    status=status,
                    run_config=config,
                    created_at=utc_now_naive(),
                    updated_at=utc_now_naive(),
                    **self.owner,
                )
            )
        return run

    def finish(self, run: UUID) -> None:
        with self.lab.admin.begin() as db:
            db.execute(sa.update(Run).where(Run.id == run).values(status="cancelled"))

    def rows(self) -> list[Any]:
        query = sa.text("SELECT to_jsonb(r) FROM skill_evaluation_runs r ORDER BY r.id")
        with self.lab.admin.connect() as db:
            return list(db.scalars(query))

    def version(self) -> str:
        with self.lab.admin.connect() as db:
            return db.scalar(sa.text("SELECT version_num FROM alembic_version")) or ""

    def config(self, *, as_app: bool = False) -> Config:
        return alembic_config(self.lab.app_url if as_app else self.lab.admin_url)


@pytest.fixture(scope="module")
def installed() -> Iterator[Upgrade]:
    with rls_lab(revision=BEFORE) as lab:
        with lab.admin.begin() as db:
            tenant, org, user, _ = _actor(db, lab.tenant_a)
            skill, cases = uuid4(), uuid4()
            scope = {"tenant_id": tenant, "org_id": org, "user_id": user}
            db.execute(sa.insert(Skill).values(id=skill, name="Report", slug="report", **scope))
            db.execute(
                sa.insert(SkillEvaluationSet).values(
                    id=cases, user_id=user, skill_id=skill, name="Report", evals=[]
                )
            )
            db.execute(sa.text(f'GRANT ALL ON alembic_version TO "{lab.role}"'))
        yield Upgrade(lab, {"user_id": user, "skill_id": skill, "evaluation_set_id": cases})


@pytest.fixture
def upgrade(installed: Upgrade) -> Iterator[Upgrade]:
    assert installed.version() == BEFORE
    yield installed
    with installed.lab.admin.begin() as db:
        db.execute(sa.delete(Run))
    if installed.version() != BEFORE:
        command.downgrade(installed.config(), BEFORE)


@pytest.mark.parametrize("as_app", [False, True], ids=["superuser", "bound_by_rls"])
@pytest.mark.parametrize("kind", ["answer", "agent"])
@pytest.mark.parametrize("path", [None, "legacy"])
@pytest.mark.parametrize("status", UNFINISHED)
def test_an_unfinished_run_of_the_old_path_stops_the_upgrade(
    upgrade: Upgrade, status: str, path: str | None, kind: str, as_app: bool
) -> None:
    upgrade.add("completed", paid(kind, path), kind=kind)
    left = upgrade.add(status, paid(kind, path), kind=kind)
    before = upgrade.rows()
    config = upgrade.config(as_app=as_app)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="^1 paid skill evaluation.*previous version again"):
            command.upgrade(config, TARGET)
        assert (upgrade.version(), upgrade.rows()) == (BEFORE, before)
    upgrade.finish(left)
    finished = upgrade.rows()
    command.upgrade(config, TARGET)
    assert (upgrade.version(), upgrade.rows()) == (TARGET, finished)


def test_finished_runs_and_runs_through_the_gateway_do_not_stop_it(upgrade: Upgrade) -> None:
    for kind in ("answer", "agent"):
        for status in FINISHED:
            upgrade.add(status, paid(kind, None), kind=kind)
            upgrade.add(status, paid(kind, "legacy"), kind=kind)
        for status in UNFINISHED:
            upgrade.add(status, paid(kind, "llm_gateway"), kind=kind)
    for config in (None, {}, {"v": 1}, {"quote": {}}):
        upgrade.add("queued", config)
    before = upgrade.rows()
    for _ in range(2):
        command.upgrade(upgrade.config(), TARGET)
        assert (upgrade.version(), upgrade.rows()) == (TARGET, before)
        command.stamp(upgrade.config(), BEFORE)


async def test_only_quotes_of_the_old_path_expire(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as previous:
        previous.setattr(evaluation_send, "SEND_PATH", "legacy")
        runs, old = await lane.quote("old")
    current = await lane.quote("current")
    accepted = await lane.queue("accepted")
    async with TestSession() as db:
        before = (await db.get_one(Run, accepted[1])).run_config
        config = alembic_config(db.get_bind().engine.url)
    for step in (command.downgrade, command.upgrade):
        await asyncio.to_thread(step, config, BEFORE if step is command.downgrade else TARGET)

    refused = await lane.client.post(runs, json=old)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "quote_changed")
    async with TestSession() as db:
        assert not list(await db.scalars(sa.select(Attempt)))
        assert (await db.get_one(Run, accepted[1])).run_config == before
        assert await db.scalar(sa.select(sa.func.count()).select_from(Run)) == 1
    for job in (accepted, await lane.submit(*current), await lane.queue("renewed")):
        await lane.run(job)
        assert await lane.poll(job) == "completed"
    await lane.check(6, 3)
