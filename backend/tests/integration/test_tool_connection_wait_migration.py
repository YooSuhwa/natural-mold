"""Connection waits stay inside their company and keep one active hold per target (2-1, 2-A14)."""

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import ProgrammingError

from alembic import command
from app.config import settings
from app.models.conversation_run import utc_now_naive
from app.models.tool_connection_wait import (
    WAIT_TTL,
    ToolConnectionWait,
    ToolConnectionWaitCredential,
)
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_schema_migration import _reject

BEFORE = "i105_email_verify_attempts"
TARGET = "i106_tool_connection_waits"
_TABLES = ("tool_connection_waits", "tool_connection_wait_credentials")


def _wait(graph: dict[str, UUID], **values: object) -> sa.Insert:
    now = utc_now_naive()
    row: dict[str, object] = {
        "id": uuid4(),
        "tenant_id": graph["tenants"],
        "org_id": graph["organizations"],
        "conversation_id": graph["conversations"],
        "agent_id": graph["agents"],
        "user_id": graph["users"],
        "target_kind": "input",
        "input_id": graph["conversation_run_inputs"],
        "requirements": [],
        "status": "verifying",
        "available_at": now,
        "expires_at": now + WAIT_TTL,
        "created_at": now,
        "updated_at": now,
    }
    row.update(values)
    return sa.insert(ToolConnectionWait).values(**row)


def _link(wait_id: UUID, tenant: UUID) -> sa.Insert:
    return sa.insert(ToolConnectionWaitCredential).values(
        wait_id=wait_id, credential_id=uuid4(), tenant_id=tenant
    )


def _graph(db: Connection, tenant: UUID) -> dict[str, UUID]:
    return insert_work_graph(db, tenant)


@pytest.fixture
def migrated(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[RlsLab, list[dict[str, UUID]]]]:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        with lab.admin.begin() as db:
            graphs = [_graph(db, t) for t in (lab.tenant_a, lab.tenant_b)]
        command.upgrade(config, TARGET)
        command.downgrade(config, BEFORE)
        command.upgrade(config, TARGET)
        yield lab, graphs


def test_wait_rows_follow_the_target_and_hold_it_once(
    migrated: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, (graph, other) = migrated
    with lab.admin.begin() as db:
        run = graph["conversation_runs"]
        for values, constraint in (
            ({"target_kind": "goal"}, "ck_tool_conn_wait_kind"),
            ({"status": "paused"}, "ck_tool_conn_wait_status"),
            ({"last_outcome": "lost"}, "ck_tool_conn_wait_outcome"),
            ({"continuation": "later"}, "ck_tool_conn_wait_continuation"),
            ({"status": "released"}, "ck_tool_conn_wait_released"),
            ({"check_seq": -1}, "ck_tool_conn_wait_counters"),
            ({"transient_streak": -1}, "ck_tool_conn_wait_counters"),
            ({"submit_failures": -1}, "ck_tool_conn_wait_counters"),
            ({"input_id": None}, "ck_tool_conn_wait_target"),
            ({"source_run_id": run}, "ck_tool_conn_wait_target"),
            ({"slots": []}, "ck_tool_conn_wait_target"),
            ({"target_kind": "retry"}, "ck_tool_conn_wait_target"),
            (
                {"target_kind": "retry", "source_run_id": run, "slots": []},
                "ck_tool_conn_wait_target",
            ),
            ({"target_kind": "checkpoint"}, "ck_tool_conn_wait_target"),
            ({"target_kind": "checkpoint", "source_run_id": run}, "ck_tool_conn_wait_target"),
        ):
            _reject(db, _wait(graph, **values), "23514", constraint=constraint)
        _reject(db, _wait(graph, tenant_id=other["tenants"]), "23503")
        held = uuid4()
        db.execute(_wait(graph, id=held))
        _reject(db, _wait(graph, status="waiting"), "23505")
        _reject(db, _wait(graph, status="continuing"), "23505")
        _reject(
            db,
            _wait(graph, target_kind="retry", source_run_id=graph["conversation_runs"]),
            "23505",
        )
        db.execute(_link(held, graph["tenants"]))
        db.execute(
            sa.update(ToolConnectionWait)
            .where(ToolConnectionWait.id == held)
            .values(status="released", continuation="dispatched")
        )
        db.execute(_wait(graph, target_kind="retry", source_run_id=graph["conversation_runs"]))
        run_hold = _wait(
            graph, target_kind="checkpoint", input_id=None, source_run_id=graph["conversation_runs"]
        )
        db.execute(run_hold.values(slots=[], status="continuing"))
        _reject(db, run_hold.values(id=uuid4(), slots=[], status="waiting"), "23505")
        db.execute(
            sa.update(ToolConnectionWait)
            .where(ToolConnectionWait.target_kind != "checkpoint")
            .values(status="superseded")
        )
    with pytest.raises(RuntimeError, match=TARGET):
        command.downgrade(alembic_config(lab.admin_url), BEFORE)
    with lab.admin.begin() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
        db.execute(sa.update(ToolConnectionWait).values(status="expired"))
    command.downgrade(alembic_config(lab.admin_url), BEFORE)
    with lab.admin.connect() as db:
        assert not sa.inspect(db).has_table("tool_connection_waits")
    command.upgrade(alembic_config(lab.admin_url), TARGET)


def test_another_company_never_reads_or_writes_a_wait(
    migrated: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, graphs = migrated
    app = sa.create_engine(lab.app_url)
    try:
        with app.begin() as db:
            for table in _TABLES:
                assert db.scalar(
                    sa.text(
                        "SELECT relrowsecurity AND relforcerowsecurity "
                        "AND NOT pg_has_role(relowner, 'MEMBER') "
                        "AND has_table_privilege(oid,'SELECT') "
                        "AND has_table_privilege(oid,'INSERT') "
                        "AND has_table_privilege(oid,'UPDATE') "
                        "AND has_table_privilege(oid,'DELETE') "
                        "AND NOT has_table_privilege(oid,'TRUNCATE') "
                        "FROM pg_class WHERE oid = CAST(:table AS regclass)"
                    ),
                    {"table": table},
                )
        waits: dict[UUID, UUID] = {}
        for graph, foreign in (graphs, graphs[::-1]):
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id',:id,true)"),
                    {"id": str(graph["tenants"])},
                )
                waits[graph["tenants"]] = wait = uuid4()
                db.execute(_wait(graph, id=wait))
                db.execute(_link(wait, graph["tenants"]))
                for denied_insert in (_wait(foreign), _link(wait, foreign["tenants"])):
                    with pytest.raises(ProgrammingError) as denied, db.begin_nested():
                        db.execute(denied_insert)
                    assert getattr(denied.value.orig, "sqlstate", None) == "42501"
        for graph in graphs:
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id',:id,true)"),
                    {"id": str(graph["tenants"])},
                )
                assert list(db.scalars(sa.select(ToolConnectionWait.id))) == [
                    waits[graph["tenants"]]
                ]
                assert list(db.scalars(sa.select(ToolConnectionWaitCredential.wait_id))) == [
                    waits[graph["tenants"]]
                ]
                foreign = next(t for t in waits if t != graph["tenants"])
                changed = db.execute(
                    sa.update(ToolConnectionWait)
                    .where(ToolConnectionWait.id == waits[foreign])
                    .values(status="canceled")
                )
                assert changed.rowcount == 0
                removed = db.execute(
                    sa.delete(ToolConnectionWaitCredential).where(
                        ToolConnectionWaitCredential.wait_id == waits[foreign]
                    )
                )
                assert removed.rowcount == 0
        with app.begin() as db:
            assert list(db.scalars(sa.select(ToolConnectionWait.id))) == []
            assert list(db.scalars(sa.select(ToolConnectionWaitCredential.wait_id))) == []
        with lab.admin.connect() as db:
            assert db.scalar(sa.select(sa.func.count()).select_from(ToolConnectionWait)) == 2
            assert (
                db.scalar(sa.select(sa.func.count()).select_from(ToolConnectionWaitCredential)) == 2
            )
        for graph in graphs:
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id',:id,true)"),
                    {"id": str(graph["tenants"])},
                )
                own = waits[graph["tenants"]]
                db.execute(
                    sa.delete(ToolConnectionWaitCredential).where(
                        ToolConnectionWaitCredential.wait_id == own
                    )
                )
                assert (
                    db.execute(
                        sa.delete(ToolConnectionWait).where(ToolConnectionWait.id == own)
                    ).rowcount
                    == 1
                )
    finally:
        app.dispose()


def test_a_deleted_run_or_input_finds_its_waits_by_an_index(
    migrated: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    """Rollout: wait rows are never deleted, so deleting a run or a queue input must find
    its waits through an index, not by reading every company's waits. The statement is
    the one the cascading foreign key runs, with a generic plan."""
    lab, _ = migrated
    with lab.admin.begin() as db:
        db.exec_driver_sql("SET LOCAL enable_seqscan = off")
        db.exec_driver_sql("SET LOCAL plan_cache_mode = force_generic_plan")
        for prepared in (
            "PREPARE wait_cascade(uuid) AS "
            "DELETE FROM ONLY tool_connection_waits WHERE $1 = input_id",
            "PREPARE wait_cascade(uuid) AS "
            "DELETE FROM ONLY tool_connection_waits WHERE $1 = source_run_id",
        ):
            db.exec_driver_sql(prepared)
            plan = "\n".join(
                str(line)
                for line in db.exec_driver_sql(
                    "EXPLAIN EXECUTE wait_cascade('0b5e7c1a-4d2f-4a6b-9c3e-8f1d2a7b6c5e')"
                ).scalars()
            )
            db.exec_driver_sql("DEALLOCATE wait_cascade")
            assert "Seq Scan" not in plan, plan
            assert "Index" in plan, plan
