"""Initialize the database login used by Compose before Alembic runs."""

import os

import psycopg
import sqlalchemy as sa
from psycopg import sql
from sqlalchemy.engine import URL, Connection, make_url

from app.config import settings
from app.migrations.org_authz_v1.audit_grants import DAILY_PURGE, grant_audit_access
from app.migrations.org_authz_v1.rls_activation import app_role, require_app_role_not_owner
from app.migrations.org_authz_v1.rls_policies import grant_app_role_sql
from app.migrations.org_authz_v1.rls_runtime_tables import precreate_runtime_tables
from app.security.rls_role_check import ROOM_TABLES_WITHOUT_UPDATE


def _create_login(db: Connection, role: str, password: str) -> None:
    raw = db.connection.driver_connection
    if not isinstance(raw, psycopg.Connection):
        raise TypeError("Application role provisioning requires a psycopg connection")
    verifier = raw.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
    statement = sql.SQL("CREATE ROLE {} LOGIN NOBYPASSRLS PASSWORD {}").format(
        sql.Identifier(role), sql.Literal(verifier.decode())
    )
    with raw.cursor() as cursor:
        cursor.execute(statement)


def _follow_rls_setting(db: Connection, role: str) -> None:
    enforced = sa.text(
        "SELECT relforcerowsecurity FROM pg_class WHERE oid = to_regclass('public.conversations')"
    )
    if not settings.db_rls_enabled and db.scalar(enforced):
        raise RuntimeError(
            "RLS is still on: set DB_RLS_ENABLED=true, or first run "
            "`python -m app.migrations.org_authz_v1.rls_activation disable`"
        )
    quoted = db.dialect.identifier_preparer.quote_identifier(role)
    bypass = "NOBYPASSRLS" if settings.db_rls_enabled else "BYPASSRLS"
    db.exec_driver_sql(f"ALTER ROLE {quoted} {bypass}")


def _limit_room_grants(db: Connection, role: str) -> None:
    quote = db.dialect.identifier_preparer.quote_identifier
    present = set(sa.inspect(db).get_table_names(schema="public"))
    for name in sorted(present & ROOM_TABLES_WITHOUT_UPDATE):
        db.exec_driver_sql(f"REVOKE UPDATE ON public.{quote(name)} FROM {quote(role)}")
    sequence = "room_assignment_status_outbox_seq_seq"
    if sequence in sa.inspect(db).get_sequence_names(schema="public"):
        db.execute(
            sa.DDL(
                "REVOKE SELECT ON SEQUENCE public.%(sequence)s FROM %(role)s",
                context={"sequence": quote(sequence), "role": quote(role)},
            )
        )


def ensure_app_role(db: Connection, password: str) -> bool:
    role = app_role(db)
    if not role or not password:
        raise RuntimeError("Set a separate application login and password before migration")
    db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext('moldy.ensure_app_role'))"))
    if db.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname=:role"), {"role": role}):
        require_app_role_not_owner(db, role)
        if db.scalar(
            sa.text("""
                SELECT EXISTS (SELECT FROM pg_roles
                WHERE pg_has_role(:role, oid, 'MEMBER')
                  AND (rolsuper OR (rolbypassrls AND rolname <> :role)))
            """),
            {"role": role},
        ):
            raise RuntimeError("The application role must not inherit superuser or RLS bypass")
        _follow_rls_setting(db, role)
        return False

    _create_login(db, role, password)
    _follow_rls_setting(db, role)
    if db.scalar(sa.text("SELECT to_regclass('public.tenants')")):
        precreate_runtime_tables(db)
    for statement in grant_app_role_sql(db.dialect.identifier_preparer.quote, role):
        db.exec_driver_sql(statement)
    _limit_room_grants(db, role)
    if db.scalar(sa.text("SELECT to_regprocedure(:signature)"), {"signature": DAILY_PURGE}):
        grant_audit_access(db, role)
    return True


def _migration_url() -> URL:
    if not settings.migration_database_url:
        raise RuntimeError("Set MIGRATION_DATABASE_URL before migration")
    url = make_url(settings.migration_database_url)
    app = make_url(settings.database_url)
    if (
        url.get_backend_name() != "postgresql"
        or (url.host, url.port, url.database) != (app.host, app.port, app.database)
        or app.username != "moldy_app"
    ):
        raise RuntimeError("Expected the Compose PostgreSQL database and moldy_app login")
    if mode := url.query.get("ssl"):
        if not isinstance(mode, str):
            raise ValueError("Expected a single PostgreSQL SSL mode")
        url = url.difference_update_query(["ssl"]).update_query_dict({"sslmode": mode})
    return url.set(drivername="postgresql+psycopg")


def main() -> None:
    engine = sa.create_engine(_migration_url(), hide_parameters=True, poolclass=sa.NullPool)
    with engine.begin() as db:
        ensure_app_role(db, os.environ["PGPASSWORD"])


if __name__ == "__main__":
    main()
