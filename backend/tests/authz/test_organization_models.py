"""B-01 registers the reviewed tenant schema in the real application metadata."""

from typing import Protocol, runtime_checkable

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from app.database import Base
from schema_drafts.org_authz.schema import baseline_metadata


@runtime_checkable
class RevisionOperations(Protocol):
    def upgrade(self) -> None: ...
    def downgrade(self) -> None: ...


CORE_TABLES = frozenset(
    {
        "tenants",
        "tenant_members",
        "tenant_role_grants",
        "organizations",
        "organization_members",
        "organization_role_grants",
        "groups",
        "group_members",
        "org_capability_grants",
        "org_invitations",
        "tenant_domains",
        "sso_connections",
        "user_identities",
    }
)


def test_application_registers_organization_tables_and_active_org_pointer() -> None:
    assert Base.metadata.tables.keys() >= CORE_TABLES
    column = Base.metadata.tables["users"].c.last_active_org_id
    assert column.nullable
    assert {fk.ondelete for fk in column.foreign_keys} == {"SET NULL"}


def test_alembic_keeps_core_organization_revisions_on_one_chain() -> None:
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    # Then: the core organization schema remains an ancestor of the single live head.
    assert len(script.get_heads()) == 1
    assert "m80_org_capabilities_invitations" in {
        revision.revision for revision in script.walk_revisions()
    }


def test_application_metadata_creates_and_drops_all_organization_tables() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            Base.metadata.create_all(connection)
            assert set(inspect(connection).get_table_names()) >= CORE_TABLES
            Base.metadata.drop_all(connection)
    finally:
        engine.dispose()


def test_live_revisions_upgrade_downgrade_and_repeat_on_sqlite() -> None:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    modules = [
        script.get_revision(name).module
        for name in ("m78_tenants_organizations", "m79_groups", "m80_org_capabilities_invitations")
    ]
    engine = create_engine("sqlite://")
    baseline = baseline_metadata()
    try:
        with engine.begin() as connection:
            baseline.create_all(connection)
            with Operations.context(MigrationContext.configure(connection)):
                for _ in range(2):
                    for module in modules:
                        assert isinstance(module, RevisionOperations)
                        module.upgrade()
                    assert set(inspect(connection).get_table_names()) >= CORE_TABLES
                    for module in reversed(modules):
                        assert isinstance(module, RevisionOperations)
                        module.downgrade()
                    # Then: all original tables and columns survive without the new pointer.
                    assert set(inspect(connection).get_table_names()) == set(baseline.tables)
                    assert "last_active_org_id" not in {
                        column["name"] for column in inspect(connection).get_columns("users")
                    }
    finally:
        engine.dispose()
