"""Start-up check for the RLS app role (plan 8.8, I-06).

With ``DB_RLS_ENABLED=true`` the ``DATABASE_URL`` role must not be able to
step around the m92 policies: not a superuser, not ``BYPASSRLS``, not the
owner of any Moldy table (an owner can ``ALTER TABLE ... DISABLE ROW LEVEL
SECURITY``), and every protected table must actually have RLS enabled and
forced. ``APP_ENV=production`` refuses to start on any issue; other
environments log warnings. Nothing runs when the flag is off or off PostgreSQL.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.database import platform_session
from app.migrations.org_authz_v1.rls_manifest import (
    CLASSIFIED,
    SEPARATE_READ_TABLES,
    protected_tables,
)

logger = logging.getLogger(__name__)

_TARGET = text(
    "SELECT current_user, current_database(), current_schema(), "
    "inet_server_addr()::text, inet_server_port(), pg_postmaster_start_time()"
)

_ROLE = text(
    "SELECT coalesce(bool_or(rolsuper), false) AS rolsuper, "
    "coalesce(bool_or(rolbypassrls), false) AS rolbypassrls "
    "FROM pg_roles WHERE pg_has_role(current_user, oid, 'MEMBER')"
)
_TABLES = text(
    "SELECT c.relname, pg_has_role(current_user, c.relowner, 'MEMBER') AS owned, "
    "c.relrowsecurity AND c.relforcerowsecurity AS forced, "
    "EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid "
    "AND p.polname = 'tenant_boundary' AND p.polcmd='*' "
    "AND p.polpermissive AND p.polroles = ARRAY[0::oid] "
    "AND p.polqual IS NOT NULL AND p.polwithcheck IS NOT NULL) "
    "AND (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) = "
    "CASE WHEN c.relname IN :separate_read THEN 2 ELSE 1 END "
    "AND (c.relname NOT IN :separate_read OR EXISTS (SELECT 1 FROM pg_policy p "
    "WHERE p.polrelid = c.oid AND p.polname = 'tenant_boundary_read' AND p.polcmd='r' "
    "AND p.polpermissive AND p.polroles = ARRAY[0::oid] "
    "AND p.polqual IS NOT NULL AND p.polwithcheck IS NULL)) AS policed, "
    "has_table_privilege(c.oid, 'SELECT') AND has_table_privilege(c.oid, 'INSERT') "
    "AND CASE WHEN c.relname = 'audit_events' THEN "
    "NOT has_table_privilege(c.oid, 'DELETE, TRUNCATE') AND "
    "NOT has_any_column_privilege(c.oid, 'UPDATE') AND "
    "has_function_privilege(to_regprocedure('public.purge_deleted_tenant_audit(uuid)'), "
    "'EXECUTE') AND has_function_privilege("
    "to_regprocedure('public.purge_audit_events(uuid,timestamp,integer)'), 'EXECUTE') "
    "ELSE has_table_privilege(c.oid, 'DELETE') END AS writable, "
    "has_table_privilege(c.oid, 'UPDATE') AS updatable "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p')"
).bindparams(bindparam("separate_read", value=sorted(SEPARATE_READ_TABLES), expanding=True))


@dataclass(frozen=True, slots=True)
class RoleFacts:
    superuser: bool
    bypass_rls: bool
    owned: tuple[str, ...]
    unforced: tuple[str, ...]
    unpoliced: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    ungranted: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()
    unexpected_update: tuple[str, ...] = ()


def _sample(names: Iterable[str]) -> str:
    items = sorted(names)
    head = ", ".join(items[:5])
    return head + (f" (+{len(items) - 5} more)" if len(items) > 5 else "")


def rls_role_issues(facts: RoleFacts) -> list[str]:
    issues: list[str] = []
    if facts.missing:
        issues.append("Missing RLS tables: " + _sample(facts.missing))
    if facts.unknown:
        issues.append("Unclassified RLS tables: " + _sample(facts.unknown))
    if facts.ungranted:
        issues.append("Missing DML grants: " + _sample(facts.ungranted))
    if facts.unexpected_update:
        issues.append("Unexpected UPDATE grants: " + _sample(facts.unexpected_update))
    if facts.superuser:
        issues.append(
            "DATABASE_URL role is (or is a member of) a superuser; superusers bypass RLS."
        )
    if facts.bypass_rls:
        issues.append(
            "DATABASE_URL role has (or is a member of a role with) BYPASSRLS; "
            "use a separate non-bypass app role."
        )
    if facts.owned:
        issues.append(
            "DATABASE_URL role owns (directly or by membership) Moldy tables ("
            + _sample(facts.owned)
            + "); run migrations as MIGRATION_DATABASE_URL and REASSIGN OWNED to it "
            "(docs/operator-setup.md section 8)."
        )
    if facts.unpoliced:
        issues.append(
            "The tenant_boundary policy is missing or misconfigured on "
            + _sample(facts.unpoliced)
            + "; run "
            "`python -m app.migrations.org_authz_v1.rls_activation enable` to install it."
        )
    if facts.unforced:
        issues.append(
            "RLS is not enabled and forced on " + _sample(facts.unforced) + "; apply m92 with "
            "DB_RLS_ENABLED=true or run `python -m app.migrations.org_authz_v1.rls_activation "
            "enable`."
        )
    return issues


async def read_role_facts(db: AsyncSession) -> RoleFacts:
    role = (await db.execute(_ROLE)).one()
    rows = (await db.execute(_TABLES)).all()
    return _facts(role, rows)


ROOM_TABLES_WITHOUT_UPDATE = frozenset(
    {
        "room_assignment_status_outbox",
        "room_execution_bindings",
        "room_file_publications",
        "room_instruction_files",
        "room_message_file_outputs",
        "room_message_files",
        "room_progress_sources",
    }
)


TABLES_WITHOUT_UPDATE = ROOM_TABLES_WITHOUT_UPDATE | {"audit_events"}


def _facts(role, rows) -> RoleFacts:
    protected = set(protected_tables(row.relname for row in rows))
    return RoleFacts(
        missing=tuple(sorted(set(protected_tables(CLASSIFIED)) - protected)),
        unknown=tuple(sorted(protected - CLASSIFIED)),
        ungranted=tuple(
            sorted(
                r.relname
                for r in rows
                if r.relname in protected
                and (not r.writable or (not r.updatable and r.relname not in TABLES_WITHOUT_UPDATE))
            )
        ),
        unexpected_update=tuple(
            sorted(r.relname for r in rows if r.relname in TABLES_WITHOUT_UPDATE and r.updatable)
        ),
        superuser=bool(role.rolsuper),
        bypass_rls=bool(role.rolbypassrls),
        owned=tuple(sorted(row.relname for row in rows if row.relname in protected and row.owned)),
        unforced=tuple(
            sorted(row.relname for row in rows if row.relname in protected and not row.forced)
        ),
        unpoliced=tuple(
            sorted(row.relname for row in rows if row.relname in protected and not row.policed)
        ),
    )


def _sync_target(dsn: str):
    url = make_url(dsn).set(drivername="postgresql+psycopg")
    engine = create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 10})
    try:
        with engine.connect() as conn:
            facts = _facts(conn.execute(_ROLE).one(), conn.execute(_TABLES).all())
            return tuple(conn.execute(_TARGET).one()), rls_role_issues(facts)
    finally:
        engine.dispose()


async def verify_targets(db: AsyncSession, config: Settings) -> list[str]:
    try:
        primary = tuple((await db.execute(_TARGET)).one())
        sync, issues = await asyncio.to_thread(_sync_target, config.database_url_sync)
    except Exception:
        raise RuntimeError("Unable to verify RLS database targets.") from None
    if primary != sync or primary[0] != make_url(config.database_url).username:
        issues.append("RLS roles or actual database targets differ.")
    return issues


async def enforce_rls_role_safety(settings: Settings) -> None:
    if not settings.db_rls_enabled or not settings.database_url.startswith("postgresql"):
        return
    async with platform_session("startup.rls_role_check") as db:
        issues = rls_role_issues(await read_role_facts(db))
        if not issues and settings.app_env == "production":
            issues.extend(await verify_targets(db, settings))
    if not issues:
        return
    if settings.app_env == "production":
        raise RuntimeError("Refusing to start with DB_RLS_ENABLED: " + " ".join(issues))
    for issue in issues:
        logger.warning("rls_role_check: %s", issue)
