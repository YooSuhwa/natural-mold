"""PostgreSQL retention, scope and immutability of assistant Room results."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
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
from app.models.message_event import MessageEvent
from app.models.room_journal import RoomCommandReceipt
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomMessage
from app.models.room_work_execution import RoomAssignmentRun
from app.services.platform.tenant_data_scope import REDACTED
from app.services.platform.tenant_export_archive import write_archive
from app.services.platform.tenant_purge_rows import delete_company
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_schema_migration import _reject  # noqa: PLC2701

BEFORE = "i75_room_metadata"
TARGET = "i76_room_results"


def _source(db: Connection, graph: dict[str, UUID], run: UUID | None = None) -> UUID:
    return db.execute(
        sa.insert(MessageEvent)
        .values(
            conversation_id=graph["conversations"],
            assistant_msg_id=str(run or graph["conversation_runs"]),
            events=[],
            status="completed",
        )
        .returning(MessageEvent.id)
    ).scalar_one()


def _write(graph: dict[str, UUID], trace: UUID) -> sa.Insert:
    return sa.insert(RoomAssignmentResult).values(
        room_id=graph["rooms"],
        org_id=graph["organizations"],
        tenant_id=graph["tenants"],
        assignment_id=graph["room_assignments"],
        request_id=graph["room_requests"],
        run_id=graph["conversation_runs"],
        conversation_id=graph["conversations"],
        trace_id=trace,
        ordinal=2,
        frame=3,
        body=f"Preview {trace.hex}",
        source_policy_version="source",
        policy_version="current",
        policy_semantic_digest="c" * 64,
        detector_version="detector",
    )


def _receipt(db: Connection, graph: dict[str, UUID], operation: str) -> UUID:
    return db.execute(
        sa.insert(RoomCommandReceipt)
        .values(
            room_id=graph["rooms"],
            tenant_id=graph["tenants"],
            org_id=graph["organizations"],
            actor_user_id=graph["users"],
            member_period_id=graph["room_member_periods"],
            command_id=uuid4(),
            operation=operation,
            request_digest="d" * 64,
            digest_version="tenant-hmac-v1:0a0b0c0d",
        )
        .returning(RoomCommandReceipt.id)
    ).scalar_one()


@pytest.fixture
def upgraded(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[RlsLab, list[dict[str, UUID]]]]:
    with rls_lab() as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        command.downgrade(config, BEFORE)
        with lab.admin.begin() as db:
            graphs = [insert_work_graph(db, tenant) for tenant in (lab.tenant_a, lab.tenant_b)]
        # Round-trip pre-existing work without manufacturing publication evidence.
        command.upgrade(config, TARGET)
        command.downgrade(config, BEFORE)
        command.upgrade(config, TARGET)
        yield lab, graphs


def test_room_result_requires_one_exact_source_and_an_immutable_requester_approval(
    upgraded: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, (first, foreign) = upgraded
    with lab.admin.begin() as db:
        db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert (
            list(db.scalars(sa.select(RoomAssignment.room_output_public_eligible))) == [False] * 2
        )
        assert (
            list(db.scalars(sa.select(RoomAssignmentRun.room_output_public_eligible)))
            == [False] * 2
        )
        assert not db.scalar(sa.select(RoomAssignmentResult.id).limit(1))
        trace, other_trace = _source(db, first), _source(db, foreign)
        candidate = _write(first, trace)
        _reject(db, candidate.values(trace_id=other_trace), "23503")
        # A second trace in this same hidden conversation still belongs to another physical run.
        _reject(db, candidate.values(trace_id=_source(db, first, uuid4())), "23503")
        _reject(db, candidate.values(run_id=foreign["conversation_runs"]), "23503")
        _reject(db, candidate.values(tenant_id=foreign["tenants"]), "23503")
        _reject(db, candidate.values(was_room_safe=True), "23514")
        for model in (RoomAssignment, RoomAssignmentRun):
            _reject(db, sa.update(model).values(room_output_public_eligible=True), "23514")
        result = db.execute(candidate.returning(RoomAssignmentResult.id)).scalar_one()
        _reject(db, candidate, "23505")
        change = sa.update(RoomAssignmentResult).where(RoomAssignmentResult.id == result)
        _reject(db, change.values(body="changed"), "23514")
        approval = change.values(approved_body="approved", approved_policy_version="latest")
        _reject(db, approval, "23514")
        _reject(db, approval.values(approved_receipt_id=_receipt(db, first, "room_edit")), "23514")
        db.execute(approval.values(approved_receipt_id=_receipt(db, first, "room_publish")))
        _reject(db, change.values(approved_body="different"), "23514")
        _reject(db, change.values(approved_receipt_id=None), "23514")
        # Either a human post or a scoped agent result can be the original reply target.
        reply = sa.update(RoomMessage).where(RoomMessage.id == foreign["room_messages"])
        _reject(db, reply.values(reply_to_result_id=result), "23503")
        own = sa.update(RoomMessage).where(RoomMessage.id == first["room_messages"])
        _reject(
            db,
            own.values(reply_to_result_id=result, reply_to_message_id=first["room_messages"]),
            "23514",
        )
        db.execute(own.values(reply_to_result_id=result))
    with pytest.raises(RuntimeError, match=TARGET):
        command.downgrade(alembic_config(lab.admin_url), BEFORE)
    with lab.admin.connect() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
        assert db.execute(
            sa.select(RoomAssignmentResult.body, RoomAssignmentResult.approved_body)
        ).one() == (f"Preview {trace.hex}", "approved")


def test_room_result_direct_publication_requires_both_original_admissions_to_be_eligible(
    upgraded: tuple[RlsLab, list[dict[str, UUID]]],
) -> None:
    lab, _graphs = upgraded
    with lab.admin.begin() as db:
        db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        for attempt_pin, run_pin in ((False, True), (True, False), (True, True)):

            def pin(
                table: sa.Table,
                values: dict[str, Any],
                attempt: bool = attempt_pin,
                run: bool = run_pin,
            ) -> None:
                if table.name == "room_assignments":
                    values["room_output_public_eligible"] = attempt
                elif table.name == "room_assignment_runs":
                    values["room_output_public_eligible"] = run

            with db.begin_nested():
                graph = insert_work_graph(db, lab.tenant_a, before_insert=pin)
                statement = _write(graph, _source(db, graph)).values(was_room_safe=True)
                if attempt_pin and run_pin:
                    db.execute(statement)
                else:
                    _reject(db, statement, "23514")


@pytest.fixture
def at_head(upgraded: tuple[RlsLab, list[dict[str, UUID]]]) -> tuple[RlsLab, list[dict[str, UUID]]]:
    lab, graphs = upgraded
    command.upgrade(alembic_config(lab.admin_url), "head")
    with lab.admin.begin() as db:
        for graph in graphs:
            trace = _source(db, graph)
            result = db.execute(
                _write(graph, trace).returning(RoomAssignmentResult.id)
            ).scalar_one()
            db.execute(
                sa.update(RoomAssignmentResult)
                .where(RoomAssignmentResult.id == result)
                .values(
                    approved_receipt_id=_receipt(db, graph, "room_publish"),
                    approved_body="Room publication",
                    approved_policy_version="latest",
                )
            )
            db.execute(
                sa.update(RoomMessage)
                .where(RoomMessage.id == graph["room_messages"])
                .values(reply_to_result_id=result)
            )
    return lab, graphs


async def test_room_results_enforce_rls_and_preserve_other_company_through_export_and_purge(
    at_head: tuple[RlsLab, list[dict[str, UUID]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, graphs = at_head
    for setting in ("data_root", "artifact_storage_dir", "upload_dir"):
        monkeypatch.setattr(settings, setting, str(tmp_path / setting))
    app = sa.create_engine(lab.app_url)
    try:
        with app.begin() as db:
            assert db.scalar(
                sa.text(
                    "SELECT relrowsecurity AND relforcerowsecurity AND "
                    "NOT pg_has_role(relowner, 'MEMBER') FROM pg_class "
                    "WHERE oid='room_assignment_results'::regclass"
                )
            )
            assert list(db.scalars(sa.select(RoomAssignmentResult.id))) == []
        for graph, foreign in (graphs, graphs[::-1]):
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                    {"tenant": str(graph["tenants"])},
                )
                assert list(db.scalars(sa.select(RoomAssignmentResult.room_id))) == [graph["rooms"]]
                with pytest.raises(ProgrammingError) as denied, db.begin_nested():
                    db.execute(_write(foreign, uuid4()))
                assert getattr(denied.value.orig, "sqlstate", None) == "42501"
    finally:
        app.dispose()
    engine = create_async_engine(async_url(lab.app_url))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        for graph in graphs:
            target = tmp_path / f"{graph['tenants']}.zip"
            async with platform_session("tenant_lifecycle.export", maker=maker) as reader:
                await reader.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                await write_archive(reader, graph["tenants"], target)
            with ZipFile(target) as archive:
                rows = [
                    json.loads(line)
                    for line in archive.read("tables/room_assignment_results.jsonl").splitlines()
                ]
                assert [(row["room_id"], row["body"], row["approved_body"]) for row in rows] == [
                    (str(graph["rooms"]), REDACTED, REDACTED)
                ]
        now = datetime.now(UTC)
        with lab.admin.begin() as db:
            db.execute(
                sa.text(
                    "UPDATE tenants SET status='deletion_scheduled', deletion_due_at=:due "
                    "WHERE id=:tenant"
                ),
                {"tenant": lab.tenant_a, "due": now - timedelta(days=1)},
            )
        async with platform_session("tenant_lifecycle.purge", maker=maker) as session:
            assert await delete_company(session, lab.tenant_a, now) is not None
        with lab.admin.connect() as db:
            assert list(db.scalars(sa.select(RoomAssignmentResult.room_id))) == [graphs[1]["rooms"]]
    finally:
        await engine.dispose()
