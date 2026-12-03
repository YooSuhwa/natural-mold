"""Exercise the i80 Rooms application-role ACL on ordinary and permissive installations."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.database import platform_session
from app.services.platform.tenant_purge_rows import delete_company
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_schema_migration import (
    _insert_rows,  # noqa: PLC2701
    _seed_actor,  # noqa: PLC2701
    _tables,  # noqa: PLC2701
)

PRE_ROOMS = "i69_tenant_role_audit_scope"
BEFORE = "i79_room_instruction_files"
TARGET = "i80_room_table_grants"
SEQUENCE = "room_assignment_status_outbox_seq_seq"
DML = {"SELECT", "INSERT", "UPDATE", "DELETE"}
IMMUTABLE = {
    "room_instruction_files",
    "room_assignment_status_outbox",
    "room_execution_bindings",
    "room_file_publications",
    "room_message_files",
    "room_message_file_outputs",
}


def _permissive_defaults(db: Connection, role: str) -> None:
    target = db.dialect.identifier_preparer.quote(role)
    for objects in ("TABLES", "SEQUENCES"):
        prefix = f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON {objects}"
        db.execute(sa.text(f"{prefix} TO {target} WITH GRANT OPTION"))
        db.execute(sa.text(f"{prefix} TO PUBLIC"))


def _unrelated_acls(db: Connection) -> tuple[dict[str, str | None], list[str]]:
    tables = db.execute(
        sa.text("""
        SELECT c.relname, c.relacl::text FROM pg_class c
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','S')
          AND c.relname <> 'rooms' AND NOT starts_with(c.relname::text, 'room_')
    """)
    )
    defaults = db.scalars(
        sa.text("""
        SELECT pg_catalog.row_to_json(a)::text FROM pg_default_acl a ORDER BY a.oid
    """)
    )
    return dict(tables.tuples().all()), list(defaults)


def _assert_room_acls(
    db: Connection, *, inherited: frozenset[tuple[str, str]] = frozenset()
) -> None:
    assert db.scalar(
        sa.text("""
        SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname = current_user
    """)
    )
    rows = db.execute(
        sa.text("""
        SELECT c.relname, c.relkind::text AS kind, pg_has_role(c.relowner, 'MEMBER') AS owner,
               a.grantee, a.privilege_type, a.is_grantable
        FROM pg_class c LEFT JOIN LATERAL aclexplode(c.relacl) a
          ON a.grantee IN (0,current_user::regrole::oid)
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','S')
          AND (c.relname = 'rooms' OR starts_with(c.relname::text,'room_'))
    """)
    )
    tables: set[str] = set()
    sequences: set[str] = set()
    actual: set[tuple[str, str]] = set()
    for name, kind, owner, grantee, privilege, grantable in rows:
        assert not owner, name
        (sequences if kind == "S" else tables).add(name)
        if grantee is not None:
            assert grantee != 0 and not grantable, (name, grantee, privilege, grantable)
            actual.add((name, privilege))
    assert sequences == {SEQUENCE}
    assert tables >= IMMUTABLE and "rooms" in tables
    expected = {
        (name, privilege)
        for name in tables
        for privilege in (DML - {"UPDATE"} if name in IMMUTABLE else DML)
    }
    assert actual == expected | {(SEQUENCE, "USAGE")}
    effective = db.execute(
        sa.text("""
        SELECT c.relname, p.privilege,
            CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, p.privilege)
                 ELSE has_table_privilege(c.oid, p.privilege) END,
            CASE WHEN c.relkind = 'S'
                 THEN has_sequence_privilege(c.oid, p.privilege || ' WITH GRANT OPTION')
                 ELSE has_table_privilege(c.oid, p.privilege || ' WITH GRANT OPTION') END
        FROM pg_class c CROSS JOIN LATERAL unnest(CASE WHEN c.relkind = 'S'
            THEN ARRAY['USAGE','SELECT','UPDATE']
            ELSE ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']
            END) AS p(privilege)
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','S')
          AND (c.relname = 'rooms' OR starts_with(c.relname::text,'room_'))
    """)
    )
    expected_effective = actual | inherited
    for name, privilege, allowed, grantable in effective:
        assert allowed is ((name, privilege) in expected_effective) and not grantable, (
            name,
            privilege,
        )


def _set_company(db: Connection, tenant_id: UUID) -> None:
    db.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {"id": str(tenant_id)})


def _exercise_data_access(lab: RlsLab, app: sa.Engine) -> None:
    owner = _seed_actor(lab, lab.tenant_a)
    with lab.admin.begin() as db:
        other = insert_work_graph(db, lab.tenant_b)
        active = insert_work_graph(db, lab.tenant_a)
        tables = _tables(db)
    rooms = tables["rooms"]
    with app.begin() as db:
        _set_company(db, lab.tenant_a)
        created = _insert_rows(db, tables, owner)
        local = rooms.c.id == created["rooms"]
        assert db.execute(rooms.update().where(local).values(name="Changed")).rowcount == 1
        assert db.scalar(sa.select(rooms.c.name).where(local)) == "Changed"
        assert db.scalar(sa.select(rooms.c.id).where(rooms.c.id == other["rooms"])) is None
        # A real assignment transition inserts an outbox row using the database-owned sequence.
        receipt = {"id": active["room_assignments"]}
        high = db.scalar(
            sa.text("SELECT max(seq) FROM room_assignment_status_outbox WHERE assignment_id=:id"),
            receipt,
        )
        assert high is not None
        assert (
            db.execute(
                sa.text("""
            UPDATE room_assignments SET status='running', wait_reason=NULL WHERE id=:id
        """),
                receipt,
            ).rowcount
            == 1
        )
        emitted = db.scalar(
            sa.text("""
            SELECT seq FROM room_assignment_status_outbox WHERE assignment_id=:id
            AND origin_kind='assignment' AND status='running' AND seq > :high
        """),
            {**receipt, "high": high},
        )
        assert emitted is not None
        assert (
            db.execute(
                sa.text("DELETE FROM room_assignment_status_outbox WHERE seq=:seq"),
                {"seq": emitted},
            ).rowcount
            == 1
        )
        # Keep the committed fixture for owner purge and check app DELETE on a second row.
        ephemeral = uuid4()
        db.execute(
            rooms.insert().values(
                id=ephemeral,
                user_id=owner.context.user_id,
                org_id=owner.context.org_id,
                tenant_id=lab.tenant_a,
            )
        )
        assert db.execute(rooms.delete().where(rooms.c.id == ephemeral)).rowcount == 1
    with lab.admin.begin() as db:
        assert db.execute(rooms.delete().where(rooms.c.id == created["rooms"])).rowcount == 1
        rows = set(db.scalars(sa.select(rooms.c.id)))
        assert created["rooms"] not in rows and {active["rooms"], other["rooms"]} <= rows


async def _purge_scheduled_company(lab: RlsLab) -> None:
    now = datetime.now(UTC)
    with lab.admin.begin() as db:
        db.execute(
            sa.text("""
            UPDATE tenants SET status='deletion_scheduled', deletion_due_at=:due WHERE id=:tenant
        """),
            {"tenant": lab.tenant_a, "due": now - timedelta(days=1)},
        )
    engine = create_async_engine(async_url(lab.app_url))
    try:
        async with platform_session(
            "tenant_lifecycle.purge", maker=async_sessionmaker(engine)
        ) as db:
            result = await delete_company(db, lab.tenant_a, now)
            assert result is not None and result.rows["rooms"] > 0
    finally:
        await engine.dispose()
    with lab.admin.connect() as db:
        assert set(db.scalars(sa.text("SELECT tenant_id FROM rooms"))) == {lab.tenant_b}
        assert set(db.scalars(sa.text("SELECT tenant_id FROM room_execution_bindings"))) == {
            lab.tenant_b
        }


@pytest.mark.parametrize(
    "permissive", [False, True], ids=["production-defaults", "permissive-defaults"]
)
def test_i80_room_acl_preserves_scope_and_ordinary_operations(
    monkeypatch: pytest.MonkeyPatch, permissive: bool
) -> None:
    with rls_lab(revision=PRE_ROOMS) as lab:
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        config = alembic_config(lab.admin_url)
        if permissive:
            with lab.admin.begin() as db:
                _permissive_defaults(db, lab.role)
        command.upgrade(config, BEFORE)
        with lab.admin.begin() as db:
            assert (
                db.scalar(
                    sa.text("SELECT has_table_privilege(:role, 'rooms', 'TRUNCATE')"),
                    {"role": lab.role},
                )
                is permissive
            )
            untouched = _unrelated_acls(db)
            assert "agents" in untouched[0] and untouched[1]
        app = sa.create_engine(lab.app_url)
        try:
            for revision in (TARGET, BEFORE, TARGET):
                if revision == BEFORE:
                    command.downgrade(config, BEFORE)
                else:
                    command.upgrade(config, TARGET)
                with app.connect() as db:
                    _assert_room_acls(db)
                with lab.admin.connect() as db:
                    assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == revision
                    assert _unrelated_acls(db) == untouched
            _exercise_data_access(lab, app)
            # The current purge service enumerates every mapped company table.
            command.upgrade(config, "head")
            asyncio.run(_purge_scheduled_company(lab))
        finally:
            app.dispose()


@pytest.fixture
def inherited_group(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[RlsLab, str]]:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        group = f"moldy_grants_fixture_{uuid4().hex[:12]}"
        quote = lab.admin.dialect.identifier_preparer.quote_identifier
        with lab.admin.begin() as db:
            db.exec_driver_sql(f"CREATE ROLE {quote(group)} NOLOGIN")
            db.exec_driver_sql(f"GRANT {quote(group)} TO {quote(lab.role)}")
            assert db.scalar(
                sa.text("""
                SELECT NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls
                    AND pg_has_role(:app, oid, 'USAGE')
                FROM pg_roles WHERE rolname=:group
            """),
                {"app": lab.role, "group": group},
            )
        try:
            yield lab, group
        finally:
            with lab.admin.begin() as db:
                db.exec_driver_sql(f"REVOKE ALL ON SEQUENCE public.{SEQUENCE} FROM {quote(group)}")
                db.exec_driver_sql(
                    f"REVOKE ALL ON TABLE public.room_instruction_files FROM {quote(group)}"
                )
                db.exec_driver_sql(f"REVOKE {quote(group)} FROM {quote(lab.role)}")
                db.exec_driver_sql(f"DROP ROLE {quote(group)}")


def test_i80_warns_and_preserves_ordinary_inherited_rights(
    inherited_group: tuple[RlsLab, str], capsys: pytest.CaptureFixture[str]
) -> None:
    lab, group = inherited_group
    grantee = lab.admin.dialect.identifier_preparer.quote_identifier(group)
    with lab.admin.begin() as db:
        db.exec_driver_sql(f"GRANT SELECT ON SEQUENCE public.{SEQUENCE} TO {grantee}")
        db.exec_driver_sql(
            f"GRANT UPDATE, REFERENCES ON TABLE public.room_instruction_files TO {grantee}"
        )
    capsys.readouterr()
    command.upgrade(alembic_config(lab.admin_url), TARGET)
    messages = [
        line
        for line in capsys.readouterr().err.splitlines()
        if f"Rooms application role {lab.role!r} retains additional inherited privileges on "
        in line
    ]
    assert len(messages) == 1
    assert SEQUENCE in messages[0] and "room_instruction_files" in messages[0]
    app = sa.create_engine(lab.app_url)
    try:
        with app.connect() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
            _assert_room_acls(
                db,
                inherited=frozenset(
                    {
                        (SEQUENCE, "SELECT"),
                        ("room_instruction_files", "UPDATE"),
                        ("room_instruction_files", "REFERENCES"),
                    }
                ),
            )
        _exercise_data_access(lab, app)
    finally:
        app.dispose()


def test_i80_aborts_then_retries_after_inherited_truncate_is_removed(
    inherited_group: tuple[RlsLab, str],
) -> None:
    lab, group = inherited_group
    grantee = lab.admin.dialect.identifier_preparer.quote_identifier(group)
    config = alembic_config(lab.admin_url)
    acl = sa.text("""
        SELECT c.relname, c.relacl::text FROM pg_class c
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','S')
          AND (c.relname='rooms' OR starts_with(c.relname::text,'room_'))
        ORDER BY c.relname
    """)
    with lab.admin.begin() as db:
        db.exec_driver_sql(f"GRANT TRUNCATE ON TABLE public.room_instruction_files TO {grantee}")
        before = db.execute(acl).all()
        assert db.scalar(
            sa.text("SELECT has_table_privilege(:app,'room_instruction_files','TRUNCATE')"),
            {"app": lab.role},
        )
    with pytest.raises(RuntimeError) as failed:
        command.upgrade(config, TARGET)
    assert "TRUNCATE" in str(failed.value).upper()
    assert "room_instruction_files" in str(failed.value) and lab.role in str(failed.value)
    with lab.admin.begin() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == BEFORE
        assert db.execute(acl).all() == before
        db.exec_driver_sql(f"REVOKE TRUNCATE ON TABLE public.room_instruction_files FROM {grantee}")
    command.upgrade(config, TARGET)
    app = sa.create_engine(lab.app_url)
    try:
        with app.connect() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
            assert db.scalar(
                sa.text("SELECT pg_has_role(current_user,:group,'USAGE')"), {"group": group}
            )
            _assert_room_acls(db)
    finally:
        app.dispose()
