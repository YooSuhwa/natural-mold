"""All staged drafts compile; data cleanup remains operationally gated."""

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Connection

from schema_drafts.org_authz.chain import DRAFTS, Draft
from schema_drafts.org_authz.schema import baseline_metadata, schema_metadata
from tests.authz.backfill_fixture import seed
from tests.authz.marketplace_migration_fixture import seed_marketplace


def execute_draft(
    connection: Connection, draft: Draft, *, downgrade: bool = False, disposable: bool = False
) -> None:
    with Operations.context(
        MigrationContext.configure(connection, opts={"org_authz_disposable_validation": disposable})
    ):
        if downgrade:
            draft.downgrade()
        else:
            draft.upgrade()


def test_revision_chain_is_complete_and_has_one_deferred_head() -> None:
    previous = "m77_side_chat_link"
    for draft in DRAFTS:
        assert draft.predecessor == previous
        previous = draft.revision
    assert len(DRAFTS) == 15
    assert previous == "m91_drop_shadow_diffs"


def test_full_reversible_draft_chain_and_deferred_cleanup_on_sqlite() -> None:
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            baseline_metadata().create_all(connection)
            for draft in DRAFTS[:4]:
                execute_draft(connection, draft)
            expected = seed(connection, schema_metadata(scope_columns=True))
            for draft in DRAFTS[4:12]:
                execute_draft(connection, draft)
                if draft.revision == "m84_authz_core":
                    expected_grants = seed_marketplace(
                        connection, schema_metadata(scope_columns=True)
                    )
                if draft.revision == "m85_marketplace_acl_to_grants":
                    grants = schema_metadata().tables["resource_grants"]
                    actual = (
                        (
                            connection.execute(
                                sa.select(
                                    grants.c.resource_id,
                                    grants.c.relation,
                                    grants.c.principal_type,
                                    grants.c.principal_id,
                                )
                            )
                        )
                        .tuples()
                        .all()
                    )
                    assert set(actual) == expected_grants
                    execute_draft(connection, draft)
                    repeated = (
                        (
                            connection.execute(
                                sa.select(
                                    grants.c.resource_id,
                                    grants.c.relation,
                                    grants.c.principal_type,
                                    grants.c.principal_id,
                                )
                            )
                        )
                        .tuples()
                        .all()
                    )
                    assert set(repeated) == expected_grants
            tables = sa.inspect(connection).get_table_names()
            assert len(tables) == 85
            with pytest.raises(ValueError, match="actual org-authz rollout receipt"):
                execute_draft(connection, DRAFTS[12])
            for draft in DRAFTS[12:]:
                execute_draft(connection, draft, disposable=True)
            tables = sa.inspect(connection).get_table_names()
            assert len(tables) == 83
            assert "marketplace_item_acl" not in tables
            assert "authz_shadow_diffs" not in tables
            conversations = schema_metadata(scope_columns=True).tables["conversations"]
            rows = (
                connection.execute(sa.select(conversations.c.id, conversations.c.user_id))
                .tuples()
                .all()
            )
            assert dict(rows) == expected
    finally:
        engine.dispose()


def test_reversible_drafts_return_to_original_schema_without_losing_content() -> None:
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            baseline_metadata().create_all(connection)
            for draft in DRAFTS[:4]:
                execute_draft(connection, draft)
            seed(connection, schema_metadata(scope_columns=True))
            for draft in DRAFTS[4:12]:
                execute_draft(connection, draft)
            for draft in reversed(DRAFTS[:12]):
                execute_draft(connection, draft, downgrade=True)
            tables = sa.inspect(connection).get_table_names()
            assert set(tables) == set(baseline_metadata().tables)
            assert (
                connection.scalar(
                    sa.select(sa.func.count()).select_from(
                        baseline_metadata().tables["conversations"]
                    )
                )
                == 4
            )
    finally:
        engine.dispose()
