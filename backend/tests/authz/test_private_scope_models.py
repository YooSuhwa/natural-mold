"""Live private models keep what the independently executed frozen m83 DDL gave them."""

from uuid import uuid4

import sqlalchemy as sa

from app.database import Base
from app.migrations.org_authz_v1.contracts import M81_SCOPED
from tests.authz.scope_migration_fixture import execute, prepare_m80

_B08_NULLABILITY_CHANGES = {
    "conversation_artifacts": {"agent_id": (False, True)},
    "marketplace_installations": {"item_id": (False, True), "version_id": (False, True)},
}
_B08_REMOVED_FOREIGN_KEYS = {
    "conversation_artifacts": {(("agent_id",), ("agents.id",), "CASCADE")},
}
_B08_REPLACED_FOREIGN_KEYS = {
    "conversation_artifacts": {(("agent_id",), ("agents.id",), "SET NULL")},
}


def _foreign_keys(table: sa.Table) -> set[tuple[tuple[str, ...], tuple[str, ...], str | None]]:
    return {
        (
            tuple(element.parent.name for element in constraint.elements),
            tuple(element.target_fullname for element in constraint.elements),
            constraint.ondelete,
        )
        for constraint in table.foreign_key_constraints
    }


def _scope_checks(table: sa.Table) -> set[tuple[str, str]]:
    return {
        (str(constraint.name), "".join(str(constraint.sqltext).split()).lower())
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
        and constraint.name is not None
        and (
            "org_" in str(constraint.name)
            or "tenant" in str(constraint.name)
            or str(constraint.name) in {"ck_credentials_scope", "ck_agents_monthly_spend_limit"}
        )
    }


def test_private_models_keep_frozen_m83_columns_scope_and_foreign_keys() -> None:
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            prepare_m80(connection)
            for revision in (
                "m81_org_scope_columns",
                "m82_default_org_backfill",
                "m83_org_scope_not_null",
            ):
                execute(connection, revision)
            expected = sa.MetaData()
            expected.reflect(connection, only=M81_SCOPED)
        for name in M81_SCOPED:
            source, live = expected.tables[name], Base.metadata.tables[name]
            source_columns = set(source.c.keys())
            assert source_columns <= set(live.c.keys()), name
            nullability_changes = {
                column: (source.c[column].nullable, live.c[column].nullable)
                for column in source_columns
                if source.c[column].nullable != live.c[column].nullable
            }
            assert nullability_changes == _B08_NULLABILITY_CHANGES.get(name, {}), name
            source_foreign_keys = _foreign_keys(source)
            live_foreign_keys = _foreign_keys(live)
            assert source_foreign_keys - live_foreign_keys == _B08_REMOVED_FOREIGN_KEYS.get(
                name, set()
            ), name
            added = live_foreign_keys - source_foreign_keys
            assert {key for key in added if source_columns & set(key[0])} == (
                _B08_REPLACED_FOREIGN_KEYS.get(name, set())
            ), name
            assert _scope_checks(source) == _scope_checks(live), name
            for key in ("org_id", "tenant_id"):
                assert live.c[key].default is None and live.c[key].server_default is None, name
    finally:
        engine.dispose()


def test_i44_attachment_digest_matches_the_model_and_preserves_existing_rows() -> None:
    tables = sa.MetaData()
    old_id = uuid4()
    for name in (
        "message_attachments",
        "conversations",
        "conversation_runs",
        "conversation_run_inputs",
        "token_usages",
    ):
        sa.Table(name, tables, sa.Column("id", sa.Uuid(), primary_key=True))
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            tables.create_all(connection)
            connection.execute(tables.tables["message_attachments"].insert(), {"id": old_id})
            execute(connection, "i44_chat_image_descriptions")
            migrated = sa.Table("message_attachments", sa.MetaData(), autoload_with=connection)
            live = Base.metadata.tables["message_attachments"]
            for digest in (migrated.c.content_sha256, live.c.content_sha256):
                assert digest.type.compile(dialect=connection.dialect) == "VARCHAR(64)"
                assert digest.nullable and digest.server_default is None
            assert connection.execute(
                sa.select(migrated.c.id, migrated.c.content_sha256)
            ).one() == (
                old_id.hex,
                None,
            )
            execute(connection, "i44_chat_image_descriptions", downgrade=True)
            restored = sa.Table("message_attachments", sa.MetaData(), autoload_with=connection)
            assert list(restored.c.keys()) == ["id"]
            assert connection.scalar(sa.select(restored.c.id)) == old_id.hex
    finally:
        engine.dispose()
