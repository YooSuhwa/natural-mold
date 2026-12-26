import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DBAPIError

from alembic import command
from app.authz.org_context import OrgContext
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import install_policies
from app.models.skill import Skill
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import (
    SkillEvaluationCaseFeedback as Feedback,
)
from app.models.skill_evaluation import (
    SkillEvaluationCleanup as Cleanup,
)
from app.models.skill_evaluation import (
    SkillEvaluationRun as Run,
)
from app.models.skill_evaluation import (
    SkillEvaluationSet as EvaluationSet,
)
from app.models.skill_evaluation import (
    SkillEvaluationTrial as Trial,
)
from app.models.user import User
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor

TARGET = "s02_skill_evaluation_trials"


def _predecessor() -> str:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision(TARGET)
    assert revision and isinstance(revision.down_revision, str)
    return revision.down_revision


BEFORE = _predecessor()


@dataclass(frozen=True)
class Example:
    ctx: OrgContext
    skill_id: UUID
    set_id: UUID

    @property
    def scope(self):
        return {
            "tenant_id": self.ctx.tenant_id,
            "org_id": self.ctx.org_id,
            "user_id": self.ctx.user_id,
        }

    @property
    def parent(self):
        return {
            "skill_id": self.skill_id,
            "user_id": self.ctx.user_id,
            "evaluation_set_id": self.set_id,
        }

    def skill(self):
        return Skill(id=self.skill_id, name="Spreadsheet", slug=self.skill_id.hex, **self.scope)

    def cases(self):
        return EvaluationSet(
            id=self.set_id,
            skill_id=self.skill_id,
            user_id=self.ctx.user_id,
            name="Example",
            evals=[{"input": "saved"}],
        )


def _seed_old(lab):
    with lab.admin.begin() as db:
        tenant, org, user, _ = _actor(db, lab.tenant_a)
        sample = Example(OrgContext(org, tenant, user), uuid4(), uuid4())
        db.execute(
            sa.insert(Skill).values(
                id=sample.skill_id, name="Example", slug="sample", **sample.scope
            )
        )
        db.execute(
            sa.insert(EvaluationSet).values(
                id=sample.set_id, user_id=user, skill_id=sample.skill_id, name="Test", evals=[]
            )
        )
        old = sa.Table(Run.__tablename__, sa.MetaData(), autoload_with=db, resolve_fks=False)
        assert "kind" not in old.c
        run_id = uuid4()
        db.execute(
            old.insert().values(
                id=run_id,
                status="completed",
                summary={"pass_rate": 0.75},
                benchmark={"lift": 0.25},
                case_results=[{"case_index": 0, "pass_rate": 0.75}],
                run_config={"v": 2, "quote": {"prompt": "independent-4"}},
                created_at=utc_now_naive(),
                updated_at=utc_now_naive(),
                completed_at=utc_now_naive(),
                **sample.parent,
            )
        )
        db.execute(
            sa.insert(Feedback).values(
                run_id=run_id, user_id=user, case_index=0, verdict="agree", comment="preserved"
            )
        )
    return sample, run_id


def _old_snapshot(lab, run_id):
    with lab.admin.connect() as db:
        return db.execute(
            sa.select(
                Run.status,
                Run.summary,
                Run.benchmark,
                Run.case_results,
                Run.run_config,
                Feedback.verdict,
                Feedback.comment,
            )
            .join(Feedback, Run.id == Feedback.run_id)
            .where(Run.id == run_id)
        ).one()


def _settings(lab, monkeypatch):
    monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
    monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    return alembic_config(lab.admin_url)


def _bind(db, tenant, org, user, scope=""):
    db.execute(
        sa.text("""SELECT set_config('app.tenant_id',:tenant,true),
                          set_config('app.org_id',:org,true), set_config('app.user_id',:user,true),
                          set_config('app.scope',:scope,true)"""),
        {
            "tenant": str(tenant or ""),
            "org": str(org or ""),
            "user": str(user or ""),
            "scope": scope,
        },
    )


def _reject(db, stmt, code):
    with pytest.raises(DBAPIError) as caught, db.begin_nested():
        db.execute(stmt)
    assert getattr(caught.value.orig, "sqlstate", None) == code, caught.value.orig


def _downgrade_blocked(lab, config):
    with pytest.raises(RuntimeError, match="agent evaluation data must be retained"):
        command.downgrade(config, BEFORE)
    with lab.admin.connect() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET


@pytest.mark.parametrize("rls", [True, False])
def test_answer_data_survives_upgrade_downgrade_and_agent_rows_prevent_loss(monkeypatch, rls):
    with rls_lab(revision=BEFORE) as lab:
        config = _settings(lab, monkeypatch)
        sample, answer = _seed_old(lab)
        before = _old_snapshot(lab, answer)
        if not rls:
            with lab.admin.begin() as db:
                db.execute(sa.text("ALTER TABLE skill_evaluation_runs DISABLE ROW LEVEL SECURITY"))
        command.upgrade(config, TARGET)
        assert _old_snapshot(lab, answer) == before
        with lab.admin.begin() as db:
            assert db.scalar(sa.select(Run.kind).where(Run.id == answer)) == "answer"
            indexes = sa.inspect(db).get_indexes(Run.__tablename__)
            assert any(
                item["column_names"] == ["skill_id", "kind", "created_at"] for item in indexes
            )
            _reject(db, sa.insert(Run).values(**sample.parent, kind="unknown"), "23514")
            for table in (Trial.__tablename__, Cleanup.__tablename__):
                flags = db.execute(
                    sa.text("""
                    SELECT relrowsecurity, relforcerowsecurity FROM pg_class
                    WHERE oid=to_regclass(:table)
                """),
                    {"table": table},
                ).one()
                assert flags == (rls, rls)
            _reject(db, sa.update(Run).where(Run.id == answer).values(kind="agent"), "23514")
        command.downgrade(config, BEFORE)
        assert _old_snapshot(lab, answer) == before
        with lab.admin.connect() as db:
            assert "kind" not in {c["name"] for c in sa.inspect(db).get_columns(Run.__tablename__)}
        command.upgrade(config, TARGET)
        monkeypatch.setattr(settings, "skill_evaluation_enabled", False)
        for state, expired in (
            ("queued", False),
            ("cancelled", False),
            ("queued", True),
            ("completed", True),
        ):
            run_id = uuid4()
            quote = {
                "kind": "agent",
                "expires": "2000-01-01T00:00:00Z" if expired else "2100-01-01T00:00:00Z",
            }
            retained = {"v": 2, "quote": quote, "payload_expired": state == "completed"}
            with lab.admin.begin() as db:
                db.execute(
                    sa.insert(Run).values(
                        **sample.parent,
                        id=run_id,
                        kind="agent",
                        status=state,
                        run_config=retained,
                        completed_at=None if state == "queued" else utc_now_naive(),
                    )
                )
            _downgrade_blocked(lab, config)
            with lab.admin.begin() as db:
                assert db.scalar(sa.select(Run.status).where(Run.id == run_id)) == state
                assert db.scalar(sa.select(Run.run_config).where(Run.id == run_id)) == retained
                db.execute(sa.delete(Run).where(Run.id == run_id))
        with lab.admin.begin() as db:
            db.execute(sa.update(Run).where(Run.id == answer).values(cleanup_pending=True))
        _downgrade_blocked(lab, config)
        with lab.admin.begin() as db:
            db.execute(sa.update(Run).where(Run.id == answer).values(cleanup_pending=False))
        assert _old_snapshot(lab, answer) == before


def test_disabling_the_worker_keeps_trials_and_unresolved_cleanup_across_downgrade(monkeypatch):
    with rls_lab(revision=BEFORE) as lab:
        config = _settings(lab, monkeypatch)
        sample, answer = _seed_old(lab)
        before = _old_snapshot(lab, answer)
        command.upgrade(config, TARGET)
        run, trial, key = uuid4(), uuid4(), uuid4()
        with lab.admin.begin() as db:
            db.execute(
                sa.insert(Run).values(
                    id=run,
                    **sample.parent,
                    kind="agent",
                    status="failed",
                    completed_at=utc_now_naive(),
                    run_config={"v": 2, "quote": {"kind": "agent"}},
                )
            )
            db.execute(
                sa.insert(Trial).values(
                    id=trial,
                    run_id=run,
                    **sample.scope,
                    case_index=0,
                    repeat_index=0,
                    arm="without_skill",
                    status="unmeasured",
                    reason_code="sandbox_error",
                )
            )
        monkeypatch.setattr(settings, "skill_evaluation_enabled", False)
        assert not asyncio.run(SkillEvaluationWorker().start(reconcile_stale=True))
        _downgrade_blocked(lab, config)
        with lab.admin.begin() as db:
            db.execute(sa.update(Run).where(Run.id == run).values(cleanup_pending=True))
            db.execute(
                sa.insert(Cleanup).values(
                    resource_key=key,
                    resource_type="sandbox",
                    run_id=run,
                    trial_id=trial,
                    **sample.scope,
                )
            )
        _downgrade_blocked(lab, config)
        with lab.admin.connect() as db:
            assert db.scalar(sa.select(Run.cleanup_pending).where(Run.id == run)) is True
            assert (
                db.scalar(sa.select(Trial.reason_code).where(Trial.id == trial)) == "sandbox_error"
            )
            assert (
                db.scalar(sa.select(Cleanup.resource_key).where(Cleanup.trial_id == trial)) == key
            )
        assert _old_snapshot(lab, answer) == before


def test_forced_trial_policy_survives_reinstall_and_parent_cascade_checks_old_scope(monkeypatch):
    with rls_lab(revision=BEFORE) as lab:
        config = _settings(lab, monkeypatch)
        sample, answer = _seed_old(lab)
        command.upgrade(config, TARGET)
        owner = sample.ctx
        run, trial, other_user, key = [uuid4() for _ in range(4)]
        with lab.admin.begin() as db:
            install_policies(db)
            db.execute(
                sa.insert(User).values(
                    id=other_user, name="Team", email=f"{other_user}@example.test"
                )
            )
            system = Example(owner, uuid4(), uuid4())
            sibling = uuid4()
            db.execute(
                sa.insert(Skill).values(
                    id=sibling,
                    name="Sibling",
                    slug="sibling",
                    **sample.scope,
                )
            )
            db.execute(
                sa.insert(Skill).values(
                    id=system.skill_id,
                    name="System",
                    slug="system-example",
                    user_id=owner.user_id,
                    is_system=True,
                )
            )
            db.execute(
                sa.insert(EvaluationSet).values(
                    id=system.set_id,
                    user_id=owner.user_id,
                    skill_id=system.skill_id,
                    name="System",
                    evals=[],
                )
            )
            for invalid in (
                system.parent,
                {**sample.parent, "user_id": other_user},
                {**sample.parent, "evaluation_set_id": system.set_id},
            ):
                _reject(db, sa.insert(Run).values(**invalid, kind="agent"), "23514")
            db.execute(
                sa.insert(Run).values(id=run, **sample.parent, kind="agent", status="running")
            )
        with sa.create_engine(lab.app_url).begin() as db:
            assert db.scalar(
                sa.text(
                    "SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles "
                    "WHERE rolname=current_user"
                )
            )
            _bind(db, owner.tenant_id, owner.org_id, owner.user_id)
            insert = sa.insert(Trial).values(
                run_id=run,
                **sample.scope,
                case_index=2,
                repeat_index=0,
                arm="with_skill",
                record={"private": "fixture"},
            )
            db.execute(insert.values(id=trial))
            temporary = uuid4()
            db.execute(
                insert.values(id=temporary, case_index=49, repeat_index=2, reason_code="x" * 40)
            )
            assert db.scalar(sa.select(Trial.reason_code).where(Trial.id == temporary)) == "x" * 40
            assert (
                db.execute(
                    sa.update(Trial).where(Trial.id == temporary).values(passed=False)
                ).rowcount
                == 1
            )
            assert db.execute(sa.delete(Trial).where(Trial.id == temporary)).rowcount == 1
            db.execute(
                sa.insert(Cleanup).values(
                    **sample.scope,
                    run_id=run,
                    trial_id=trial,
                    resource_key=key,
                    resource_type="sandbox",
                )
            )
            _reject(db, insert.values(run_id=answer), "42501")
            _reject(db, insert, "23505")
            _reject(db, insert.values(case_index=3, reason_code="x" * 41), "22001")
            for change in (
                {"case_index": -1},
                {"case_index": 50},
                {"repeat_index": -1},
                {"repeat_index": 3},
                {"arm": "other"},
                {"status": "unknown"},
                {"cost_usd": -1},
                {"model_calls": -1},
                {"duration_ms": -1},
            ):
                _reject(db, insert.values(**{"case_index": 3, **change}), "23514")
            for changes in (
                {"id": uuid4()},
                {"kind": "answer"},
                {"user_id": other_user},
                {"skill_id": system.skill_id},
                {"evaluation_set_id": system.set_id},
            ):
                _reject(db, sa.update(Run).where(Run.id == run).values(**changes), "23514")
            scope_changes = (
                {"run_id": answer},
                {"tenant_id": lab.tenant_b},
                {"org_id": uuid4()},
                {"user_id": other_user},
            )
            for changes in (
                *scope_changes,
                {"id": uuid4()},
                {"repeat_index": 1},
                {"case_index": 3},
                {"arm": "without_skill"},
            ):
                _reject(db, sa.update(Trial).where(Trial.id == trial).values(**changes), "23514")
            for changes in (
                *scope_changes,
                {"trial_id": uuid4()},
                {"resource_key": uuid4()},
                {"resource_type": "workspace"},
            ):
                _reject(
                    db,
                    sa.update(Cleanup).where(Cleanup.resource_key == key).values(**changes),
                    "23514",
                )
            for changes in ({"user_id": other_user}, {"skill_id": sibling}):
                savepoint = db.begin_nested()
                db.execute(
                    sa.update(EvaluationSet)
                    .where(EvaluationSet.id == sample.set_id)
                    .values(**changes)
                )
                assert not db.scalar(sa.select(Trial.id).where(Trial.id == trial))
                _reject(db, insert.values(case_index=3), "42501")
                savepoint.rollback()
            _reject(db, sa.delete(Run).where(Run.id == run), "23503")
            for tenant, org, user, scope in (
                (None, None, None, ""),
                (owner.tenant_id, None, None, ""),
                (owner.tenant_id, owner.org_id, other_user, ""),
                (owner.tenant_id, uuid4(), owner.user_id, ""),
                (lab.tenant_b, owner.org_id, owner.user_id, ""),
                (None, owner.org_id, owner.user_id, ""),
                (owner.tenant_id, None, owner.user_id, ""),
                (owner.tenant_id, owner.org_id, None, ""),
                (owner.tenant_id, owner.org_id, owner.user_id, "platform"),
            ):
                _bind(db, tenant, org, user, scope)
                assert db.scalar(sa.select(Trial.record).where(Trial.id == trial)) is None
                assert (
                    db.scalar(sa.select(Cleanup.resource_key).where(Cleanup.resource_key == key))
                    is None
                )
                assert (
                    db.execute(
                        sa.update(Trial).where(Trial.id == trial).values(passed=True)
                    ).rowcount
                    == 0
                )
                assert db.execute(sa.delete(Trial).where(Trial.id == trial)).rowcount == 0
                assert (
                    db.execute(sa.delete(Cleanup).where(Cleanup.resource_key == key)).rowcount == 0
                )
                _reject(db, insert.values(case_index=7), "42501")
            _bind(db, owner.tenant_id, owner.org_id, owner.user_id)
            db.execute(sa.delete(Cleanup).where(Cleanup.resource_key == key))
            for org, user in ((owner.org_id, other_user), (uuid4(), owner.user_id)):
                _bind(db, owner.tenant_id, org, user)
                for target, uid in (
                    (Run, run),
                    (EvaluationSet, sample.set_id),
                    (Skill, sample.skill_id),
                ):
                    _reject(db, sa.delete(target).where(target.id == uid), "42501")
            _bind(db, owner.tenant_id, owner.org_id, owner.user_id)
            assert db.scalar(sa.select(Trial.record).where(Trial.id == trial)) == {
                "private": "fixture"
            }
            db.execute(sa.delete(Run).where(Run.id == run))
            trusted = uuid4()
            db.execute(
                sa.insert(Run).values(id=trusted, **sample.parent, kind="agent", status="cancelled")
            )
            db.execute(insert.values(run_id=trusted))
            _bind(db, None, None, None, "platform")
            assert not db.scalar(sa.select(Trial.id).where(Trial.run_id == trusted))
            assert db.execute(sa.delete(Run).where(Run.id == trusted)).rowcount == 1
        with lab.admin.connect() as db:
            assert db.scalar(sa.select(Trial.id).where(Trial.id == trial)) is None
            assert db.scalar(sa.select(Trial.id).where(Trial.run_id == trusted)) is None
