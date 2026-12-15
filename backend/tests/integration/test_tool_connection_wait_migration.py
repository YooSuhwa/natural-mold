"""Connection waits stay inside their company and keep one active hold per target (2-1, 2-A14)."""

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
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
from tests.integration.test_tool_receipt_auth_rejected_migration import _receipt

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


MERGE = "i112_merge_spend_and_waits"
MAIN_PARENT = "i111_spend_breakdown"
WAIT_PARENT = "i110_merge_logins_and_waits"
_LOOKUP_INDEXES = ("ix_tool_conn_wait_input", "ix_tool_conn_wait_source_run")
_CATALOG = {
    "columns": "SELECT table_name, column_name, data_type, is_nullable, column_default, "
    "row_number() OVER (PARTITION BY table_name ORDER BY ordinal_position) "
    "FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 6",
    "indexes": "SELECT tablename, indexname, indexdef FROM pg_indexes "
    "WHERE schemaname = 'public' ORDER BY 1, 2",
    "constraints": "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
    "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2",
    "policies": "SELECT tablename, policyname, cmd, qual, with_check FROM pg_policies "
    "WHERE schemaname = 'public' ORDER BY 1, 2",
    "row_security": "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
    "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' ORDER BY 1",
    "grants": "SELECT table_name, grantee, privilege_type "
    "FROM information_schema.role_table_grants WHERE table_schema = 'public' ORDER BY 1, 2, 3",
}


def _schema(lab: RlsLab) -> dict[str, list[tuple[object, ...]]]:
    """The catalog rows a schema dump compares, with this lab's own app role made generic."""
    with lab.admin.connect() as db:
        return {
            name: sorted(
                (
                    tuple("APP_ROLE" if value == lab.role else value for value in row)
                    for row in db.exec_driver_sql(query)
                ),
                key=repr,
            )
            for name, query in _CATALOG.items()
        }


def _version(lab: RlsLab) -> list[str]:
    with lab.admin.connect() as db:
        return sorted(db.scalars(sa.text("SELECT version_num FROM alembic_version")))


def _use(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
    monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    return alembic_config(lab.admin_url)


def test_an_install_from_the_early_waits_revision_gets_the_lookup_indexes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C13: the first i106 build had no input_id/source_run_id indexes; upgrading such an
    install to head creates them, and a fresh install is left as it is."""
    with rls_lab(revision=MERGE) as lab:
        _early_install_gets_the_indexes(lab, _use(lab, monkeypatch))


def _early_install_gets_the_indexes(lab: RlsLab, config: Config) -> None:
    fresh = _schema(lab)
    assert {name for _, name, _ in fresh["indexes"]} >= set(_LOOKUP_INDEXES)
    with lab.admin.begin() as db:
        for name in _LOOKUP_INDEXES:
            db.exec_driver_sql(f"DROP INDEX {name}")
    command.upgrade(config, "head")
    assert _schema(lab) == fresh
    command.upgrade(config, "head")
    command.downgrade(config, "-1")
    command.upgrade(config, "head")
    assert _schema(lab) == fresh


def test_the_merge_downgrades_to_either_parent_schema_and_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C13: one step down from head works; the documented named steps take the waits branch
    (or the spend branch) out to exactly a fresh install of that parent, refuse while active
    waits or auth_rejected receipts exist, and either path upgrades back to the head schema."""
    with rls_lab(revision=MAIN_PARENT) as lab:
        main_parent = _schema(lab)
    with rls_lab(revision=WAIT_PARENT) as lab:
        wait_parent = _schema(lab)
    with rls_lab() as lab:
        _merge_downgrades_both_ways(lab, _use(lab, monkeypatch), main_parent, wait_parent)


def _merge_downgrades_both_ways(
    lab: RlsLab,
    config: Config,
    main_parent: dict[str, list[tuple[object, ...]]],
    wait_parent: dict[str, list[tuple[object, ...]]],
) -> None:
    head = ScriptDirectory.from_config(config).get_current_head()
    at_head = _schema(lab)

    command.downgrade(config, "-1")
    assert _version(lab) == [MERGE]
    command.upgrade(config, "head")
    assert _version(lab) == [head]
    assert _schema(lab) == at_head

    with lab.admin.begin() as db:
        graph = _graph(db, lab.tenant_a)
        db.execute(_wait(graph))
        db.execute(_receipt(graph, "call-rejected", "auth_rejected"))
    with pytest.raises(RuntimeError, match="i107_tool_receipt_auth_rejected"):
        command.downgrade(config, TARGET)
    assert _version(lab) == [head]
    with lab.admin.begin() as db:
        db.exec_driver_sql("UPDATE conversation_run_tool_receipts SET status = 'completed'")
    command.downgrade(config, TARGET)
    assert _version(lab) == [TARGET, MAIN_PARENT]
    with pytest.raises(RuntimeError, match=TARGET):
        command.downgrade(config, f"{TARGET}@-1")
    assert _version(lab) == [TARGET, MAIN_PARENT]
    with lab.admin.begin() as db:
        db.execute(sa.update(ToolConnectionWait).values(status="expired"))
    command.downgrade(config, f"{TARGET}@-1")
    assert _version(lab) == [MAIN_PARENT]
    assert _schema(lab) == main_parent
    command.upgrade(config, "head")
    assert _schema(lab) == at_head

    command.downgrade(config, "i110_spend_events")
    command.downgrade(config, "i110_spend_events@-1")
    assert _version(lab) == [WAIT_PARENT]
    assert _schema(lab) == wait_parent
    command.upgrade(config, "head")
    assert _version(lab) == [head]
    assert _schema(lab) == at_head
