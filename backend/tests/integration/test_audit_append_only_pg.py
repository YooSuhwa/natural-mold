from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import anyio
import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import set_rls
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.models.user import User
from app.services.platform.tenant_purge_job import run_tenant_purge_job
from app.services.retention.job import run_retention_sweep
from scripts.ensure_app_role import ensure_app_role
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.organization_migration_fixture import organization_lab


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


def _insert(db: sa.Connection, tenant: UUID | None, days: int, **fields: object) -> UUID:
    event_id = uuid4()
    db.execute(
        sa.insert(AuditEvent).values(
            id=event_id,
            actor_type="system",
            target_type="organization",
            action="org.update",
            tenant_id=tenant,
            outcome="success",
            created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days),
            **fields,
        )
    )
    return event_id


def _check_app_grants(db: sa.Connection) -> None:
    permissions = db.execute(
        sa.text("""
          SELECT has_table_privilege('public.audit_events', 'SELECT'),
                 has_table_privilege('public.audit_events', 'INSERT'),
                 has_any_column_privilege('public.audit_events', 'UPDATE'),
                 has_table_privilege('public.audit_events','DELETE, TRUNCATE')
        """)
    ).one()
    assert permissions == (True, True, False, False)
    for signature in (
        "public.purge_audit_events(uuid,timestamp,integer)",
        "public.purge_deleted_tenant_audit(uuid)",
    ):
        assert db.scalar(
            sa.text("SELECT has_function_privilege(:function, 'EXECUTE')"), {"function": signature}
        ), signature


def test_audit_is_append_only_and_user_removal_only_unlinks_the_user(lab: RlsLab) -> None:
    app = sa.create_engine(lab.app_url, poolclass=sa.NullPool)
    with app.connect() as db:
        _check_app_grants(db)
        db.execute(sa.text("SET LOCAL app.scope='platform'"))
        owner = uuid4()
        db.execute(sa.insert(User).values(id=owner, email=f"{owner}@example.test", name="Kim"))
        event = _insert(
            db,
            lab.tenant_a,
            0,
            actor_user_id=owner,
            target_owner_user_id=owner,
            owner_user_id=owner,
        )
        for statement in (
            sa.update(AuditEvent).where(AuditEvent.id == event).values(outcome="failure"),
            sa.delete(AuditEvent).where(AuditEvent.id == event),
        ):
            with pytest.raises(ProgrammingError) as refused, db.begin_nested():
                db.execute(statement)
            assert getattr(refused.value.orig, "sqlstate", None) == "42501"
        db.execute(sa.delete(User).where(User.id == owner))
        assert db.execute(
            sa.select(
                AuditEvent.actor_user_id,
                AuditEvent.owner_user_id,
                AuditEvent.target_owner_user_id,
                AuditEvent.action,
            ).where(AuditEvent.id == event)
        ).one() == (None, None, None, "org.update")


@pytest.mark.parametrize(
    ("policy", "days"),
    [
        ({}, 365),
        ({"audit_retention_days": 90}, 90),
        ({"audit_retention_days": 3650}, 3650),
        ({"audit_retention_days": "90"}, 365),
        ({"audit_retention_days": 10}, 365),
    ],
)
def test_purge_requires_both_backup_and_expiry(
    lab: RlsLab, policy: dict[str, object], days: int
) -> None:
    app = sa.create_engine(lab.app_url, poolclass=sa.NullPool)
    with app.connect() as db:
        db.execute(sa.text("SET LOCAL app.scope='platform'"))
        db.execute(sa.update(Tenant).where(Tenant.id == lab.tenant_a).values(settings=policy))
        oldest = _insert(db, lab.tenant_a, days + 3)
        old = _insert(db, lab.tenant_a, days + 2)
        keep = _insert(db, lab.tenant_a, days - 1)
        foreign = _insert(db, lab.tenant_b, days + 5)
        platform = _insert(db, None, days + 5)
        purge = sa.text("SELECT public.purge_audit_events(:tenant, :before, :n)")
        now = datetime.now(UTC).replace(tzinfo=None)
        params = {"tenant": lab.tenant_a, "before": None, "n": 1}
        assert db.scalar(purge, params) == 0
        assert db.scalar(purge, {**params, "before": now - timedelta(days=days + 1)}) == 1
        assert db.scalar(purge, {**params, "before": now - timedelta(days=days + 2, hours=12)}) == 0
        assert db.scalar(purge, {**params, "before": now + timedelta(days=1)}) == 1
        assert db.scalar(purge, {**params, "before": now + timedelta(days=1)}) == 0
        assert not db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id.in_([oldest, old])))
        for key in (keep, foreign, platform):
            assert db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id == key)) == key


@pytest.fixture
def cleanup_lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


async def test_daily_cleanup_and_company_purge_as_the_app_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cleanup_lab: RlsLab
) -> None:
    lab = cleanup_lab
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    archive = tmp_path / "backup"
    monkeypatch.setattr(settings, "audit_archive_dir", str(archive))
    now = datetime.now(UTC)
    with lab.admin.begin() as db:
        old = _insert(db, lab.tenant_a, 400)
        recent = _insert(db, lab.tenant_a, 1)
        platform = _insert(db, None, 400)
    engine = create_async_engine(async_url(lab.app_url))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        unavailable = anyio.Path(archive)
        await unavailable.write_text("disk unavailable")
        with pytest.raises(NotADirectoryError):
            await run_retention_sweep(maker=maker, now=now)
        with lab.admin.connect() as db:
            assert db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id == old)) == old
        await unavailable.unlink()
        results = await run_retention_sweep(maker=maker, now=now)
        path = anyio.Path(archive) / str(lab.tenant_a) / f"{(now - timedelta(days=1)).date()}.jsonl"
        assert str(recent) in await path.read_text()
        assert results[lab.tenant_a][lab.tenant_a].audit_events == 1
        with lab.admin.begin() as db:
            assert db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id == old)) is None
            assert db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id == recent)) == recent
            assert db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id == platform)) == platform
            db.execute(
                sa.update(Tenant)
                .where(Tenant.id == lab.tenant_a)
                .values(status="deletion_scheduled", deletion_due_at=now - timedelta(days=1))
            )
        completed = await run_tenant_purge_job(maker=maker, now=now)
        assert any(item.tenant_id == lab.tenant_a for item in completed)
        with lab.admin.connect() as db:
            assert db.scalar(sa.select(Tenant.id).where(Tenant.id == lab.tenant_a)) is None
            assert db.scalar(sa.select(Tenant.id).where(Tenant.id == lab.tenant_b)) == lab.tenant_b
    finally:
        await engine.dispose()


def test_apply_remove_and_reapply_preserves_history(monkeypatch: pytest.MonkeyPatch) -> None:
    target = "au01_audit_append_only"
    with rls_lab() as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        revision = ScriptDirectory.from_config(config).get_revision(target)
        assert revision is not None and isinstance(revision.down_revision, str)
        with lab.admin.begin() as db:
            key = _insert(db, lab.tenant_a, 1)
        command.downgrade(config, revision.down_revision)
        with lab.admin.connect() as db:
            assert db.scalar(
                sa.text("SELECT has_table_privilege(:role, 'audit_events', 'DELETE')"),
                {"role": lab.role},
            )
        command.upgrade(config, target)
        with sa.create_engine(lab.app_url, poolclass=sa.NullPool).connect() as db:
            _check_app_grants(db)
            db.execute(sa.text("SET LOCAL app.scope='platform'"))
            assert db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id == key)) == key


@pytest.mark.parametrize("already_applied", [False, True])
def test_provision_application_role_once_on_existing_volume(
    monkeypatch: pytest.MonkeyPatch,
    already_applied: bool,
) -> None:
    role, password = "moldy_app_" + uuid4().hex[:16], uuid4().hex
    with organization_lab(at_head=True) as lab:
        admin = lab.engine
        if not already_applied:
            revision = ScriptDirectory.from_config(lab.config).get_revision(
                "au01_audit_append_only"
            )
            assert revision is not None and isinstance(revision.down_revision, str)
            command.downgrade(lab.config, revision.down_revision)
        app_url = admin.url.set(username=role, password=password)
        monkeypatch.setattr(settings, "database_url", async_url(app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(admin.url))
        with admin.begin() as db:
            assert ensure_app_role(db, password)
        quoted = admin.dialect.identifier_preparer.quote_identifier(role)
        try:
            if not already_applied:
                command.upgrade(lab.config, "au01_audit_append_only")
            with admin.begin() as db:
                db.exec_driver_sql(f"REVOKE UPDATE ON public.agents FROM {quoted}")
            with admin.begin() as db:
                assert not ensure_app_role(db, password)
            with sa.create_engine(app_url, poolclass=sa.NullPool).connect() as db:
                _check_app_grants(db)
                assert not db.scalar(sa.text("SELECT has_table_privilege('agents','UPDATE')"))
                assert db.scalar(sa.text("SELECT has_table_privilege('agents','SELECT')"))
                for table in (
                    "room_instruction_files",
                    "room_message_files",
                    "room_progress_sources",
                ):
                    assert not db.scalar(
                        sa.text("SELECT has_table_privilege(:table, 'UPDATE')"), {"table": table}
                    )
                assert db.scalar(
                    sa.text("""
                        SELECT has_sequence_privilege(
                            'room_assignment_status_outbox_seq_seq','USAGE')
                          AND NOT has_sequence_privilege(
                            'room_assignment_status_outbox_seq_seq','SELECT')
                    """)
                )
                assert db.scalar(sa.text("SELECT to_regclass('public.checkpoint_migrations')"))
        finally:
            with admin.begin() as db:
                db.exec_driver_sql(f"DROP OWNED BY {quoted}")
                db.exec_driver_sql(f"DROP ROLE {quoted}")


def test_the_compose_login_follows_the_rls_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    role, password = "moldy_app_" + uuid4().hex[:16], uuid4().hex
    filtered = sa.text("""
        SELECT count(*) FROM pg_class
        WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p')
          AND row_security_active(oid)
    """)
    with organization_lab(at_head=True) as lab:
        admin = lab.engine
        app_url = admin.url.set(username=role, password=password)
        monkeypatch.setattr(settings, "database_url", async_url(app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(admin.url))
        try:
            for enabled in (False, True, False):
                monkeypatch.setattr(settings, "db_rls_enabled", enabled)
                with admin.begin() as db:
                    ensure_app_role(db, password)
                with sa.create_engine(app_url, poolclass=sa.NullPool).connect() as db:
                    assert bool(db.scalar(filtered)) is enabled
                    _check_app_grants(db)
        finally:
            quoted = admin.dialect.identifier_preparer.quote_identifier(role)
            with admin.begin() as db:
                db.exec_driver_sql(f"DROP OWNED BY {quoted}")
                db.exec_driver_sql(f"DROP ROLE {quoted}")


def test_an_upgrade_that_lost_the_rls_setting_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    role, password = "moldy_app_" + uuid4().hex[:16], uuid4().hex
    bypass = sa.text("SELECT rolbypassrls FROM pg_roles WHERE rolname=:role")
    with organization_lab(at_head=True) as lab:
        admin = lab.engine
        app_url = admin.url.set(username=role, password=password)
        monkeypatch.setattr(settings, "database_url", async_url(app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(admin.url))
        try:
            monkeypatch.setattr(settings, "db_rls_enabled", True)
            with admin.begin() as db:
                ensure_app_role(db, password)
                set_rls(db, enabled=True)
            with admin.begin() as db:
                ensure_app_role(db, password)

            monkeypatch.setattr(settings, "db_rls_enabled", False)
            with (
                pytest.raises(RuntimeError, match="set DB_RLS_ENABLED=true"),
                admin.begin() as db,
            ):
                ensure_app_role(db, password)
            with admin.connect() as db:
                assert db.scalar(bypass, {"role": role}) is False

            with admin.begin() as db:
                set_rls(db, enabled=False)
                ensure_app_role(db, password)
                assert db.scalar(bypass, {"role": role}) is True
        finally:
            quoted = admin.dialect.identifier_preparer.quote_identifier(role)
            with admin.begin() as db:
                db.exec_driver_sql(f"DROP OWNED BY {quoted}")
                db.exec_driver_sql(f"DROP ROLE {quoted}")


def test_retention_uses_the_public_schema_with_session_work_tables(lab: RlsLab) -> None:
    with sa.create_engine(lab.app_url, poolclass=sa.NullPool).connect() as db:
        db.execute(sa.text("SET LOCAL app.scope='platform'"))
        old = _insert(db, lab.tenant_a, 500)
        recent = _insert(db, lab.tenant_a, 30)
        db.exec_driver_sql("CREATE TEMP TABLE tenants (note text) ON COMMIT DROP")
        db.exec_driver_sql("CREATE TEMP TABLE audit_events (note text) ON COMMIT DROP")
        assert (
            db.scalar(
                sa.text(
                    "SELECT public.purge_audit_events(:tenant, now() AT TIME ZONE 'UTC', 1000)"
                ),
                {"tenant": lab.tenant_a},
            )
            == 1
        )
        for key, present in ((old, False), (recent, True)):
            assert (
                db.scalar(
                    sa.text("SELECT EXISTS (SELECT FROM public.audit_events WHERE id=:id)"),
                    {"id": key},
                )
                is present
            )
        db.execute(
            sa.text("""
                UPDATE public.tenants
                SET status='deletion_scheduled', deletion_due_at=now() - interval '1 day'
                WHERE id=:tenant
            """),
            {"tenant": lab.tenant_a},
        )
        purge = sa.text("SELECT public.purge_deleted_tenant_audit(:tenant)")
        assert db.scalar(purge, {"tenant": lab.tenant_a}) == 1
        assert (
            db.scalar(sa.text("SELECT id FROM public.audit_events WHERE id=:id"), {"id": recent})
            is None
        )


def test_only_eligible_companies_can_be_cleaned_up(lab: RlsLab) -> None:
    with sa.create_engine(lab.app_url, poolclass=sa.NullPool).connect() as db:
        db.execute(sa.text("SET LOCAL app.scope='platform'"))
        pending = _insert(db, lab.tenant_b, 1)
        purge = sa.text("SELECT public.purge_deleted_tenant_audit(:tenant)")
        assert db.scalar(purge, {"tenant": lab.tenant_b}) == 0
        db.execute(
            sa.update(Tenant)
            .where(Tenant.id == lab.tenant_b)
            .values(
                status="deletion_scheduled", deletion_due_at=datetime.now(UTC) + timedelta(days=1)
            )
        )
        assert db.scalar(purge, {"tenant": lab.tenant_b}) == 0
        assert db.scalar(sa.select(AuditEvent.id).where(AuditEvent.id == pending)) == pending
