"""Fail a deferred commit after the verified object copy in an isolated PostgreSQL cluster."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from uuid import UUID

import psycopg
from psycopg import sql
from work_fixture_seed import _isolated_admin

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


@asynccontextmanager
async def reject_one_publication(fixture: WorkFixture, version_id: UUID) -> AsyncIterator[None]:
    _isolated_admin(fixture.api_base)
    async with await psycopg.AsyncConnection.connect(
        os.environ["ROOMS_FIXTURE_ADMIN_URL"], autocommit=True
    ) as db:
        async with db.transaction():
            await db.execute("CREATE SEQUENCE s17_failed_commit")
            await db.execute("GRANT USAGE ON SEQUENCE s17_failed_commit TO moldy_gate_web")
            await db.execute("""
                CREATE FUNCTION s17_refuse_commit() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                  PERFORM nextval('public.s17_failed_commit');
                  RAISE EXCEPTION 'S17 isolated commit fault' USING ERRCODE='23514';
                END $$
                """)
            await db.execute(
                sql.SQL("""
                    CREATE CONSTRAINT TRIGGER s17_refuse_commit
                    AFTER INSERT ON room_file_publications DEFERRABLE INITIALLY DEFERRED
                    FOR EACH ROW WHEN (NEW.source_candidate_id = {})
                    EXECUTE FUNCTION s17_refuse_commit()
                    """).format(sql.Literal(version_id))
            )
        try:
            yield
            count = await (
                await db.execute("SELECT last_value,is_called FROM s17_failed_commit")
            ).fetchone()
            if count != (1, True):
                raise AssertionError(
                    "The publication transaction did not reach its deferred commit"
                )
        finally:
            async with db.transaction():
                await db.execute("DROP TRIGGER s17_refuse_commit ON room_file_publications")
                await db.execute("DROP FUNCTION s17_refuse_commit()")
                await db.execute("DROP SEQUENCE s17_failed_commit")
