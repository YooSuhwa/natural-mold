"""Storage contracts that must hold after the PostgreSQL migration chain."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Inspector, inspect

from app import models  # noqa: F401 -- register mapped tables, as in alembic/env.py
from app.database import Base
from tests.authz.i06_rls_lab import rls_lab

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def migrated_schema() -> Iterator[Inspector]:
    with rls_lab() as lab, lab.admin.connect() as connection:
        yield inspect(connection)


def test_migration_head_contains_every_mapped_table(migrated_schema: Inspector) -> None:
    for schema in {table.schema for table in Base.metadata.tables.values()}:
        expected = {t.name for t in Base.metadata.tables.values() if t.schema == schema}
        missing = expected.difference(migrated_schema.get_table_names(schema=schema))
        assert not missing, f"Missing Alembic tables in {schema or 'default schema'}: {missing}"


@pytest.mark.parametrize(
    ("table", "column", "target"),
    [
        ("marketplace_installations", "version_id", "marketplace_versions"),
        ("skill_credential_bindings", "credential_id", "credentials"),
    ],
)
def test_marketplace_references_prevent_deletion(
    migrated_schema: Inspector, table: str, column: str, target: str
) -> None:
    (foreign_key,) = [
        fk
        for fk in migrated_schema.get_foreign_keys(table)
        if fk["constrained_columns"] == [column]
    ]
    assert foreign_key["referred_table"] == target
    assert foreign_key.get("options", {}).get("ondelete") == "RESTRICT"
