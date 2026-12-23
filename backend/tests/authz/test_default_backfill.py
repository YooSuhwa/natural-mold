"""m82 preserves API callers, inherited side-chat ownership and hidden-session users."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from schema_drafts.org_authz import m82_default_org_backfill as m82
from schema_drafts.org_authz import m83_org_scope_not_null as m83
from schema_drafts.org_authz.default_org_backfill import ORG
from schema_drafts.org_authz.schema import schema_metadata
from tests.authz.backfill_fixture import seed
from tests.authz.org_authz_b02_fixture import m81_database, open_copy
from tests.authz.test_schema_draft_migrations import execute


async def test_backfill_preserves_creator_precedence_and_is_idempotent(tmp_path: Path) -> None:
    engine = open_copy(m81_database(), tmp_path)
    try:
        async with engine.begin() as conn:
            metadata = schema_metadata(scope_columns=True)
            expected = await conn.run_sync(seed, metadata)
            for _ in range(2):
                await conn.run_sync(execute, m82.upgrade)
                conversations = metadata.tables["conversations"]
                rows = (
                    (await conn.execute(sa.select(conversations.c.id, conversations.c.user_id)))
                    .tuples()
                    .all()
                )
                assert dict(rows) == expected
                assert (
                    await conn.scalar(
                        sa.select(sa.func.count()).select_from(metadata.tables["organizations"])
                    )
                    == 1
                )
                assert (
                    await conn.scalar(
                        sa.select(sa.func.count()).select_from(
                            metadata.tables["organization_role_grants"]
                        )
                    )
                    == 3
                )
            credentials = metadata.tables["credentials"]
            row = (
                await conn.execute(
                    sa.select(credentials.c.scope, credentials.c.org_id, credentials.c.tenant_id)
                )
            ).one()
            assert tuple(row) == ("platform", None, None)
            assert (await conn.scalars(sa.select(conversations.c.org_id))).all() == [ORG] * 4
            await conn.run_sync(execute, m83.upgrade)
            await conn.run_sync(execute, m83.downgrade)
            await conn.run_sync(execute, m82.downgrade)
            assert (
                await conn.scalar(
                    sa.select(sa.func.count()).select_from(metadata.tables["tenants"])
                )
                == 0
            )
            assert (await conn.scalars(sa.select(conversations.c.user_id))).all() == [None] * 4
            assert await conn.scalar(sa.select(sa.func.count()).select_from(conversations)) == 4
    finally:
        await engine.dispose()


async def test_unresolved_hidden_session_aborts_instead_of_assigning_agent_owner(
    tmp_path: Path,
) -> None:
    engine = open_copy(m81_database(), tmp_path)
    try:
        async with engine.begin() as conn:
            metadata = schema_metadata(scope_columns=True)
            await conn.run_sync(seed, metadata)
            await conn.execute(sa.delete(metadata.tables["skill_builder_sessions"]))
            with pytest.raises(ValueError, match="Cannot resolve conversation owners"):
                async with conn.begin_nested():
                    await conn.run_sync(execute, m82.upgrade)
            assert (
                await conn.scalar(
                    sa.select(sa.func.count()).select_from(metadata.tables["tenant_members"])
                )
                == 0
            )
    finally:
        await engine.dispose()
