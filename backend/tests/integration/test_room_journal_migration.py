"""Verify the journal transition with existing Rooms work and two PostgreSQL tenants."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.database import platform_session
from app.models.organization import OrganizationMember, TenantMember
from app.models.room import RoomMemberPeriod
from app.models.user import User
from app.services.platform.tenant_data_scope import REDACTED
from app.services.platform.tenant_export_archive import write_archive
from app.services.platform.tenant_purge_rows import delete_company
from app.services.user_service import delete_user
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.room_work_graph import WORK_TABLES, insert_work_graph
from tests.integration.test_room_budget_locking import _unclaim  # noqa: PLC2701
from tests.integration.test_room_schema_migration import _reject  # noqa: PLC2701

BEFORE = "i72_room_work"
TARGET = "i73_room_journal"
JOURNAL_TABLES = {"room_message_versions", "room_command_receipts", "room_events"}


def _table(db: Connection, name: str) -> sa.Table:
    return sa.Table(name, sa.MetaData(), autoload_with=db, resolve_fks=False)


@pytest.fixture
def old_work(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[RlsLab, list[dict[str, UUID]]]]:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        with lab.admin.begin() as db:
            first = insert_work_graph(db, lab.tenant_a)
            second = insert_work_graph(db, lab.tenant_b)
            _unclaim(db, second)
        yield lab, [first, second]


def _historical_rows(db: Connection, original: dict[str, sa.Table]) -> dict[str, list[Row]]:
    return {
        name: list(db.execute(sa.select(table).order_by(table.c.id)))
        for name, table in original.items()
    }


def test_i73_pins_the_initial_version_without_publishing_existing_work(
    old_work: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, graphs = old_work
    with lab.admin.connect() as db:
        original = {
            name: _table(db, name)
            for name in ("rooms", *WORK_TABLES, "conversation_runs", "conversation_run_inputs")
        }
        before = _historical_rows(db, original)
        assert {row.status for row in before["conversation_run_inputs"]} == {"pending", "claimed"}

    config = alembic_config(lab.admin_url)
    for revision in (TARGET, BEFORE, TARGET):
        if revision == BEFORE:
            command.downgrade(config, revision)
        else:
            command.upgrade(config, revision)
        with lab.admin.connect() as db:
            assert _historical_rows(db, original) == before
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == revision
            tables = set(sa.inspect(db).get_table_names())
            if revision == BEFORE:
                assert not tables.intersection(JOURNAL_TABLES)
                continue
            assert JOURNAL_TABLES.issubset(tables)
            messages = _table(db, "room_messages")
            versions = _table(db, "room_message_versions")
            requests = _table(db, "room_requests")
            assignments = _table(db, "room_assignments")
            for ids in graphs:
                message_id = ids["room_messages"]
                assert (
                    db.scalar(
                        sa.select(messages.c.current_version).where(messages.c.id == message_id)
                    )
                    == 1
                )
                assert db.execute(
                    sa.select(versions.c.version, versions.c.receipt_id, versions.c.body).where(
                        versions.c.room_id == ids["rooms"], versions.c.message_id == message_id
                    )
                ).one() == (1, None, "Synthetic task")
                assert (
                    db.scalar(
                        sa.select(requests.c.input_version).where(
                            requests.c.id == ids["room_requests"]
                        )
                    )
                    == 1
                )
                assert db.execute(
                    sa.select(assignments.c.input_message_id, assignments.c.input_version).where(
                        assignments.c.id == ids["room_assignments"]
                    )
                ).one() == (message_id, 1)
            # Backfill cannot manufacture a publication, command success or replayable wake.
            for name in ("room_command_receipts", "room_events"):
                assert db.scalar(sa.select(sa.func.count()).select_from(_table(db, name))) == 0
            assert set(db.scalars(sa.select(_table(db, "rooms").c.journal_seq))) == {0}


def _receipt(receipts: sa.Table, ids: dict[str, UUID]) -> sa.Insert:
    return receipts.insert().values(
        id=uuid4(),
        tenant_id=ids["tenants"],
        org_id=ids["organizations"],
        room_id=ids["rooms"],
        actor_user_id=ids["users"],
        member_period_id=ids["room_member_periods"],
        command_id=uuid4(),
        operation="room_edit",
        request_digest="a" * 64,
        digest_version="tenant-hmac-v1:0a0b0c0d",
    )


def _edit(
    db: Connection, tables: dict[str, sa.Table], ids: dict[str, UUID], version: int = 2
) -> None:
    receipts = tables["room_command_receipts"]
    receipt = db.scalar(_receipt(receipts, ids).returning(receipts.c.id))
    room = ids["rooms"]
    scope = {"room_id": room, "tenant_id": ids["tenants"], "org_id": ids["organizations"]}
    message = ids["room_messages"]
    body = f"Edited {message.hex}"
    db.execute(
        tables["room_message_versions"]
        .insert()
        .values(
            id=uuid4(),
            **scope,
            message_id=message,
            version=version,
            receipt_id=receipt,
            state="edited",
            body=body,
            body_digest="b" * 64,
            policy_version="test-policy",
            target_agent_ids=[str(ids["agents"])],
        )
    )
    messages = _table(db, "room_messages")
    db.execute(
        messages.update()
        .where(messages.c.id == message)
        .values(body=body, current_version=version, author_name_snapshot=f"Author {message.hex}")
    )
    db.execute(
        tables["room_events"]
        .insert()
        .values(
            id=uuid4(),
            **scope,
            seq=version - 1,
            origin_kind="command",
            origin_id=receipt,
            ordinal=0,
            frame=0,
            kind="message.edited",
            audience="room",
            message_id=message,
            message_version=version,
            object_version=version,
            policy_version="test-policy",
        )
    )
    rooms = _table(db, "rooms")
    db.execute(rooms.update().where(rooms.c.id == room).values(journal_seq=version - 1))


@pytest.fixture
def edited_rooms(
    old_work: tuple[RlsLab, list[dict[str, UUID]]],
) -> tuple[RlsLab, list[dict[str, UUID]]]:
    lab, graphs = old_work
    command.upgrade(alembic_config(lab.admin_url), TARGET)
    with lab.admin.begin() as db:
        tables = {name: _table(db, name) for name in JOURNAL_TABLES}
        for ids in graphs:
            _edit(db, tables, ids)
    return lab, graphs


def test_i73_existing_assignments_pin_immutable_content_and_reject_foreign_versions(
    edited_rooms: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, graphs = edited_rooms
    with lab.admin.begin() as db:
        tables = {name: _table(db, name) for name in JOURNAL_TABLES}
        first, foreign = graphs
        # Version 3 exists only in the other room, while both root requests still pin v1.
        _edit(db, tables, foreign, version=3)
        requests, assignments = _table(db, "room_requests"), _table(db, "room_assignments")
        assert list(db.scalars(sa.select(requests.c.input_version))) == [1, 1]
        assert list(db.scalars(sa.select(assignments.c.input_version))) == [1, 1]
        unpinned = insert_work_graph(db, lab.tenant_a, same_room=first)
        db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        messages = _table(db, "room_messages")
        _reject(
            db,
            messages.update()
            .where(messages.c.id == first["room_messages"])
            .values(current_version=3),
            "23503",
        )
        # A pin, even to a different valid local version, is write-once.
        _reject(
            db,
            assignments.update()
            .where(assignments.c.id == first["room_assignments"])
            .values(input_version=2),
            "23514",
        )
        _reject(
            db,
            requests.update()
            .where(requests.c.id == first["room_requests"])
            .values(input_version=2),
            "23514",
        )
        # Old writers during deployment may leave pins unset. Their first pin must still
        # resolve to the version of the same request message and room.
        _reject(
            db,
            assignments.update()
            .where(assignments.c.id == unpinned["room_assignments"])
            .values(input_message_id=foreign["room_messages"], input_version=3),
            "23503",
        )
        _reject(
            db,
            requests.update()
            .where(requests.c.id == unpinned["room_requests"])
            .values(input_version=3),
            "23503",
        )
        _reject(
            db,
            _receipt(tables["room_command_receipts"], first).values(digest_version="sha256-v1"),
            "23514",
        )
        for name, change in (
            ("room_message_versions", {"body": "mutated"}),
            ("room_command_receipts", {"operation": "room_post"}),
            ("room_events", {"kind": "message.posted"}),
        ):
            table = tables[name]
            _reject(
                db,
                table.update().where(table.c.room_id == first["rooms"]).values(**change),
                "23514",
            )


def test_i73_journal_rows_force_company_isolation_and_refuse_lossy_downgrade(
    edited_rooms: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, graphs = edited_rooms
    config = alembic_config(lab.admin_url)
    with lab.admin.connect() as admin:
        tables = {name: _table(admin, name) for name in JOURNAL_TABLES}
    app = sa.create_engine(lab.app_url)
    try:
        with app.begin() as db:
            assert db.scalar(
                sa.text(
                    "SELECT NOT rolsuper AND NOT rolbypassrls "
                    "FROM pg_roles WHERE rolname = current_user AND current_user = :role"
                ),
                {"role": lab.role},
            )
            policies = db.execute(
                sa.text(
                    "SELECT relname, relrowsecurity AND relforcerowsecurity AND "
                    "NOT pg_has_role(relowner, 'MEMBER') FROM pg_class "
                    "WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:tables)"
                ),
                {"tables": list(tables)},
            )
            assert dict(policies.tuples().all()) == dict.fromkeys(tables, True)
            for table in tables.values():
                assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 0
        for ids, other in (graphs, graphs[::-1]):
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                    {"tenant": str(ids["tenants"])},
                )
                for name, table in tables.items():
                    rows = list(db.scalars(sa.select(table.c.room_id)))
                    assert rows == [ids["rooms"]] * (2 if name == "room_message_versions" else 1)
                with pytest.raises(ProgrammingError) as denied, db.begin_nested():
                    db.execute(_receipt(tables["room_command_receipts"], other))
                assert getattr(denied.value.orig, "sqlstate", None) == "42501"
    finally:
        app.dispose()

    with pytest.raises(RuntimeError, match=TARGET):
        command.downgrade(config, BEFORE)
    with lab.admin.connect() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
        versions = tables["room_message_versions"]
        assert sorted(db.scalars(sa.select(versions.c.version))) == [1, 1, 2, 2]
        assert set(db.scalars(sa.select(tables["room_events"].c.room_id))) == {
            ids["rooms"] for ids in graphs
        }


@pytest.fixture
def exportable_rooms(
    edited_rooms: tuple[RlsLab, list[dict[str, UUID]]],
) -> tuple[RlsLab, list[dict[str, UUID]]]:
    # The current export/purge metadata reads every mapped table, including later revisions.
    lab, graphs = edited_rooms
    command.upgrade(alembic_config(lab.admin_url), "head")
    return lab, graphs


async def test_i73_company_export_and_purge_keep_journal_rows_with_their_company(
    exportable_rooms: tuple[RlsLab, list[dict[str, UUID]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, graphs = exportable_rooms
    for setting in ("data_root", "artifact_storage_dir", "upload_dir"):
        monkeypatch.setattr(settings, setting, str(tmp_path / setting))
    engine = create_async_engine(async_url(lab.app_url))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        for ids, foreign in (graphs, graphs[::-1]):
            target = tmp_path / f"{ids['tenants']}.zip"
            async with platform_session("tenant_lifecycle.export", maker=maker) as reader:
                await reader.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                await write_archive(reader, ids["tenants"], target)
            with ZipFile(target) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                assert manifest["tenant_id"] == str(ids["tenants"])
                excluded = (
                    str(foreign["rooms"]),
                    "Synthetic task",
                    f"Edited {ids['room_messages'].hex}",
                    f"Author {ids['room_messages'].hex}",
                    "a" * 64,
                    "b" * 64,
                )
                for name in archive.namelist():
                    entry = archive.read(name)
                    assert all(value.encode() not in entry for value in excluded), name
                for name in JOURNAL_TABLES:
                    content = archive.read(f"tables/{name}.jsonl")
                    rows = [json.loads(line) for line in content.splitlines()]
                    assert len(rows) == manifest["row_counts"][name]
                    assert {row["room_id"] for row in rows} == {str(ids["rooms"])}
                    if name == "room_message_versions":
                        assert [row["body"] for row in rows] == [REDACTED, REDACTED]
                    if name == "room_command_receipts":
                        assert rows[0]["request_digest"] == REDACTED

        now = datetime.now(UTC)
        with lab.admin.begin() as db:
            tenants = _table(db, "tenants")
            db.execute(
                tenants.update()
                .where(tenants.c.id == lab.tenant_a)
                .values(
                    status="deletion_scheduled",
                    deletion_due_at=now - timedelta(days=1),
                )
            )
        async with platform_session("tenant_lifecycle.purge", maker=maker) as db:
            assert await delete_company(db, lab.tenant_a, now) is not None
        with lab.admin.connect() as db:
            for name in JOURNAL_TABLES:
                table = _table(db, name)
                assert set(db.scalars(sa.select(table.c.tenant_id))) == {lab.tenant_b}
                own = list(db.scalars(sa.select(table.c.room_id)))
                assert own == [graphs[1]["rooms"]] * (2 if name == "room_message_versions" else 1)
    finally:
        await engine.dispose()


async def test_erasing_author_clears_shared_name_and_keeps_room_history(
    exportable_rooms: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, (first, second) = exportable_rooms
    tenant, org, room = first["tenants"], first["organizations"], first["rooms"]
    author, period, message = uuid4(), uuid4(), uuid4()
    name = "Former member"
    scope = {"tenant_id": tenant, "org_id": org, "room_id": room}
    with lab.admin.begin() as db:
        db.execute(sa.insert(User).values(id=author, name=name, email=f"{author.hex}@users.test"))
        db.execute(sa.insert(TenantMember).values(tenant_id=tenant, user_id=author))
        db.execute(
            sa.insert(OrganizationMember).values(tenant_id=tenant, org_id=org, user_id=author)
        )
        db.execute(sa.insert(RoomMemberPeriod).values(id=period, **scope, user_id=author))
        messages, versions = _table(db, "room_messages"), _table(db, "room_message_versions")
        receipts = _table(db, "room_command_receipts")
        write = _receipt(receipts, first | {"users": author, "room_member_periods": period})
        receipt = db.scalar(write.values(operation="room_post").returning(receipts.c.id))
        db.execute(
            messages.insert().values(
                id=message,
                **scope,
                thread_id=message,
                author_user_id=author,
                author_name_snapshot=name,
                member_period_id=period,
                client_request_id=message.hex,
                current_version=1,
                body="A shared note",
            )
        )
        db.execute(
            versions.insert().values(
                id=uuid4(),
                **scope,
                message_id=message,
                version=1,
                state="posted",
                body="A shared note",
                body_digest="b" * 64,
                receipt_id=receipt,
            )
        )
        db.execute(
            messages.update()
            .where(messages.c.id == second["room_messages"])
            .values(author_name_snapshot=name)
        )

    engine = create_async_engine(async_url(lab.app_url))
    try:
        async with platform_session("user.delete", maker=async_sessionmaker(engine)) as db:
            await delete_user(db, author)
            await db.commit()
    finally:
        await engine.dispose()
    with lab.admin.connect() as db:
        assert db.scalar(sa.select(User.id).where(User.id == author)) is None
        assert db.execute(
            sa.select(messages.c.author_name_snapshot, messages.c.current_version).where(
                messages.c.id == message
            )
        ).one() == (None, 1)
        assert (
            db.scalar(sa.select(versions.c.body).where(versions.c.message_id == message))
            == "A shared note"
        )
        assert db.scalar(sa.select(receipts.c.id).where(receipts.c.id == receipt)) == receipt
        assert (
            db.scalar(
                sa.select(messages.c.author_name_snapshot).where(
                    messages.c.id == second["room_messages"]
                )
            )
            == name
        )
