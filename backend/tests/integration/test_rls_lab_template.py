"""The cached prefix must not share an app role, grants, schema changes or company rows."""

from collections import Counter

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.engine import make_url

from alembic import command
from app.migrations.org_authz_v1.rls_audit import audit
from tests.authz.i06_rls_lab import rls_lab


def test_labs_share_only_the_role_independent_migration_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: Counter[str] = Counter()
    starts: list[str | None] = []
    upgrade = command.upgrade

    def trace(config: Config, revision: str) -> None:
        calls[revision] += 1
        if revision == "head":
            url = make_url(config.attributes["database_url"]).set(drivername="postgresql+psycopg")
            probe = sa.create_engine(url, poolclass=sa.NullPool)
            with probe.connect() as db:
                starts.append(
                    db.scalar(sa.text("SELECT version_num FROM alembic_version"))
                    if sa.inspect(db).has_table("alembic_version")
                    else None
                )
        upgrade(config, revision)

    monkeypatch.setattr(command, "upgrade", trace)
    with rls_lab() as first:
        with first.admin.begin() as db:
            signatures = audit(db, first.role)
            db.exec_driver_sql("CREATE TABLE only_in_first (id int)")
            db.exec_driver_sql(f'REVOKE INSERT ON login_sessions FROM "{first.role}"')
        with rls_lab() as second:
            assert first.role != second.role
            assert first.admin_url.database != second.admin_url.database
            with second.admin.connect() as db:
                assert audit(db, second.role) == signatures
                assert db.scalar(sa.text("SELECT to_regclass('only_in_first')")) is None
                assert (
                    db.scalar(
                        sa.text("SELECT has_table_privilege(:role, 'login_sessions', 'SELECT')"),
                        {"role": first.role},
                    )
                    is False
                )
                assert (
                    db.scalar(
                        sa.text("SELECT EXISTS(SELECT FROM tenants WHERE id = :id)"),
                        {"id": first.tenant_a},
                    )
                    is False
                )
                assert (
                    db.scalar(
                        sa.text(
                            "SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = :role"
                        ),
                        {"role": second.role},
                    )
                    is False
                )
    assert starts == ["i07_tenant_exports", "i07_tenant_exports"]
    assert calls["head"] == 2
    assert calls["i07_tenant_exports"] <= 1


def test_role_separated_clone_matches_full_migration() -> None:
    from tests.authz.organization_migration_fixture import alembic_head
    from tests.authz.test_organization_migrations_integration import _schema_and_rows

    # An explicit revision takes the unabridged migration path, even at the current head.
    with rls_lab(revision=alembic_head()) as full, rls_lab() as cloned:
        assert _schema_and_rows(cloned.admin) == _schema_and_rows(full.admin)
        with full.admin.connect() as original, cloned.admin.connect() as copy:
            assert audit(copy, cloned.role) == audit(original, full.role)
