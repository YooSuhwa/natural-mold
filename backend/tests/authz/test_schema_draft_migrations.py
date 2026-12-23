"""Execute m78–m80 drafts through real Alembic Operations without activating head."""

from collections.abc import Callable

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Connection

from schema_drafts.org_authz import m78_tenants_organizations as m78
from schema_drafts.org_authz import m79_groups as m79
from schema_drafts.org_authz import m80_org_capabilities_invitations as m80
from schema_drafts.org_authz import m81_org_scope_columns as m81
from schema_drafts.org_authz.schema import baseline_metadata


def execute(connection: Connection, operation: Callable[[], None]) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        operation()


def test_initial_drafts_upgrade_downgrade_and_repeat_on_sqlite() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            baseline_metadata().create_all(conn)
            for _ in range(2):
                for operation in (m78.upgrade, m79.upgrade, m80.upgrade, m81.upgrade):
                    execute(conn, operation)
                assert len(inspect(conn).get_table_names()) == 76
                columns = inspect(conn).get_columns("users")
                assert "last_active_org_id" in {column["name"] for column in columns}
                for operation in (m81.downgrade, m80.downgrade, m79.downgrade, m78.downgrade):
                    execute(conn, operation)
                assert set(inspect(conn).get_table_names()) == set(baseline_metadata().tables)
    finally:
        engine.dispose()
