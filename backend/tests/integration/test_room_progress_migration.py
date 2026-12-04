"""Worker progress markers contain no transcript and follow the owning run and original member."""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.database import platform_session
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.room_progress import RoomProgressSource
from app.services.platform.tenant_data_scope import REDACTED
from app.services.platform.tenant_export_archive import write_archive
from app.services.platform.tenant_purge_rows import delete_company
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_schema_migration import _reject  # noqa: PLC2701

BEFORE = "i80_room_table_grants"
TARGET = "i81_room_progress"


def _insert(
    graph: dict[str, UUID], *, version: int = 1, ordinal: int = 2, frame: int = 0
) -> sa.Insert:
    return sa.insert(RoomProgressSource).values(
        tenant_id=graph["tenants"],
        org_id=graph["organizations"],
        room_id=graph["rooms"],
        request_id=graph["room_requests"],
        assignment_id=graph["room_assignments"],
        member_period_id=graph["room_member_periods"],
        run_id=graph["conversation_runs"],
        conversation_id=graph["conversations"],
        trace_id=graph["trace"],
        progress_id=graph["progress"],
        owner_generation=1,
        ordinal=ordinal,
        frame=frame,
        object_version=version,
        source_policy_version="original",
        policy_version="current",
        policy_semantic_digest="a" * 64,
        detector_version="detector",
        prefix_digest="e" * 64,
        digest_version="tenant-hmac-v1:0a0b0c0d",
    )


def _run_source(db: Connection, tenant: UUID) -> dict[str, UUID]:
    graph = insert_work_graph(db, tenant)
    db.execute(
        sa.update(ConversationRun)
        .where(ConversationRun.id == graph["conversation_runs"])
        .values(status="running", is_active=True, owner_generation=1, interrupt_id=None)
    )
    graph["progress"] = uuid4()
    graph["trace"] = db.execute(
        sa.insert(MessageEvent)
        .values(
            conversation_id=graph["conversations"],
            assistant_msg_id=str(graph["conversation_runs"]),
            events=[],
            status="streaming",
        )
        .returning(MessageEvent.id)
    ).scalar_one()
    return graph


@pytest.fixture
def migrated(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[RlsLab, list[dict[str, UUID]]]]:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        with lab.admin.begin() as db:
            graphs = [_run_source(db, t) for t in (lab.tenant_a, lab.tenant_b)]
        command.upgrade(config, TARGET)
        command.downgrade(config, BEFORE)
        command.upgrade(config, TARGET)
        yield lab, graphs


def test_room_progress_scope_fence_subframe_and_predecessor_are_immutable(
    migrated: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, (first, other) = migrated
    with lab.admin.begin() as db:
        db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert not db.scalar(sa.select(RoomProgressSource.id).limit(1))
        original = _insert(first)
        _reject(db, original.values(owner_generation=0), "23514")
        _reject(db, original.values(prefix_digest="short"), "23514")
        _reject(db, original.values(digest_version="sha256-v1"), "23514")
        _reject(db, original.values(member_period_id=other["room_member_periods"]), "23503")
        _reject(db, original.values(trace_id=other["trace"]), "23503")
        _reject(db, original.values(assignment_id=other["room_assignments"]), "23503")
        _reject(db, original.values(object_version=2), "23503")
        db.execute(original)
        _reject(db, _insert(first, version=2), "23505")
        _reject(db, _insert(first, version=2, frame=1).values(progress_id=uuid4()), "23503")
        db.execute(_insert(first, version=2, frame=1))
        _reject(db, sa.update(RoomProgressSource).values(detector_version="replacement"), "23514")
        # A new owning worker cannot extend a superseded stream or adopt its public object ID.
        db.execute(
            sa.update(ConversationRun)
            .where(ConversationRun.id == first["conversation_runs"])
            .values(owner_generation=2)
        )
        _reject(db, _insert(first, version=3, ordinal=3), "23514")
        _reject(db, _insert(first).values(owner_generation=2), "23505")
        replacement = uuid4()
        db.execute(_insert(first).values(owner_generation=2, progress_id=replacement))
        db.execute(
            sa.update(ConversationRun)
            .where(ConversationRun.id == first["conversation_runs"])
            .values(status="completed", is_active=False)
        )
        _reject(
            db,
            _insert(first, version=2, ordinal=3).values(
                owner_generation=2, progress_id=replacement
            ),
            "23514",
        )
    with pytest.raises(RuntimeError, match=TARGET):
        command.downgrade(alembic_config(lab.admin_url), BEFORE)
    with lab.admin.connect() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
        assert db.scalar(sa.select(sa.func.count()).select_from(RoomProgressSource)) == 3


async def test_room_progress_role_is_tenant_confined_and_export_purge_are_scoped(
    migrated: tuple[RlsLab, list[dict[str, UUID]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, graphs = migrated
    app = sa.create_engine(lab.app_url)
    try:
        with app.begin() as db:
            assert db.scalar(
                sa.text("""SELECT relrowsecurity AND relforcerowsecurity
                AND NOT pg_has_role(relowner, 'MEMBER') AND
                has_table_privilege(oid,'SELECT') AND has_table_privilege(oid,'INSERT') AND
                has_table_privilege(oid,'DELETE') AND NOT has_table_privilege(oid,
                    'UPDATE, TRUNCATE, TRIGGER, REFERENCES, INSERT WITH GRANT OPTION,
                    SELECT WITH GRANT OPTION, DELETE WITH GRANT OPTION') AND
                NOT has_any_column_privilege(oid,'UPDATE, REFERENCES')
                FROM pg_class WHERE oid='room_progress_sources'::regclass""")
            )
            assert list(db.scalars(sa.select(RoomProgressSource.id))) == []
        for graph, foreign in (graphs, graphs[::-1]):
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id',:id,true)"),
                    {"id": str(graph["tenants"])},
                )
                db.execute(_insert(graph))
                with pytest.raises(ProgrammingError) as denied, db.begin_nested():
                    db.execute(_insert(foreign))
                assert getattr(denied.value.orig, "sqlstate", None) == "42501"
                assert list(db.scalars(sa.select(RoomProgressSource.room_id))) == [graph["rooms"]]
    finally:
        app.dispose()
    # The lifecycle service exports the current schema after the migration-specific RLS checks.
    await asyncio.to_thread(command.upgrade, alembic_config(lab.admin_url), "head")
    for setting in ("data_root", "artifact_storage_dir", "upload_dir"):
        monkeypatch.setattr(settings, setting, str(tmp_path / setting))
    engine = create_async_engine(async_url(lab.app_url))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        for graph in graphs:
            target = tmp_path / f"{graph['tenants']}.zip"
            async with platform_session("tenant_lifecycle.export", maker=maker) as reader:
                await reader.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                await write_archive(reader, graph["tenants"], target)
            with ZipFile(target) as archive:
                # The archive excludes references into all active/unchecked conversations.
                assert archive.read("tables/room_progress_sources.jsonl") == b""
            with lab.admin.begin() as db:
                db.execute(
                    sa.update(ConversationRun)
                    .where(ConversationRun.id == graph["conversation_runs"])
                    .values(status="completed", is_active=False)
                )
            async with platform_session("tenant_lifecycle.export", maker=maker) as reader:
                await reader.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                await write_archive(reader, graph["tenants"], target)
            with ZipFile(target) as archive:
                lines = archive.read("tables/room_progress_sources.jsonl").splitlines()
            assert len(lines) == 1
            row = json.loads(lines[0])
            assert (row["room_id"], row["prefix_digest"]) == (str(graph["rooms"]), REDACTED)
            assert not {"body", "text", "content"}.intersection(row)
        now = datetime.now(UTC)
        with lab.admin.begin() as db:
            db.execute(
                sa.text(
                    "UPDATE tenants SET status='deletion_scheduled', "
                    "deletion_due_at=:due WHERE id=:tenant"
                ),
                {"tenant": lab.tenant_a, "due": now - timedelta(days=1)},
            )
        async with platform_session("tenant_lifecycle.purge", maker=maker) as session:
            assert await delete_company(session, lab.tenant_a, now) is not None
        with lab.admin.connect() as db:
            assert list(db.scalars(sa.select(RoomProgressSource.room_id))) == [graphs[1]["rooms"]]
    finally:
        await engine.dispose()


def test_i81_rejects_inherited_truncate_and_reports_other_inherited_rights(
    migrated: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, _graphs = migrated
    config = alembic_config(lab.admin_url)
    command.downgrade(config, BEFORE)
    quote = lab.admin.dialect.identifier_preparer.quote_identifier
    group = quote(f"moldy_progress_rights_{uuid4().hex[:12]}")
    with lab.admin.begin() as db:
        db.exec_driver_sql(f"CREATE ROLE {group} NOLOGIN")
        db.exec_driver_sql(f"GRANT {group} TO {quote(lab.role)}")
        db.exec_driver_sql(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT UPDATE, TRUNCATE ON TABLES TO {group}"
        )
    try:
        with pytest.raises(RuntimeError, match="inherits TRUNCATE"):
            command.upgrade(config, TARGET)
        with lab.admin.begin() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == BEFORE
            db.exec_driver_sql(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE TRUNCATE ON TABLES FROM {group}"
            )
        command.upgrade(config, TARGET)
        with lab.admin.begin() as db:
            rights = db.execute(
                sa.text("""SELECT has_table_privilege(:role,'room_progress_sources','UPDATE'),
                        has_table_privilege(:role,'room_progress_sources','TRUNCATE')"""),
                {"role": lab.role},
            ).one()
            assert rights == (True, False)
    finally:
        with lab.admin.begin() as db:
            db.exec_driver_sql(f"DROP OWNED BY {group}")
            db.exec_driver_sql(f"REVOKE {group} FROM {quote(lab.role)}")
            db.exec_driver_sql(f"DROP ROLE {group}")
