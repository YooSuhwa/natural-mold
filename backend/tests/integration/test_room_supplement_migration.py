"""Native PostgreSQL coverage for versioned Room follow-up input and retention."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.database import platform_session
from app.models.room import RoomMemberPeriod
from app.models.room_journal import RoomCommandReceipt
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.models.user import User
from app.services.platform.tenant_data_scope import REDACTED
from app.services.platform.tenant_export_archive import write_archive
from app.services.platform.tenant_purge_rows import delete_company
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_schema_migration import _reject  # noqa: PLC2701

BEFORE = "i77_room_status_outbox"
TARGET = "i78_room_supplements"
type Graph = dict[str, UUID]


def _receipt(
    db: Connection,
    graph: Graph,
    *,
    operation: str = "room_followup",
    actor: UUID | None = None,
    period: UUID | None = None,
) -> UUID:
    return db.execute(
        sa.insert(RoomCommandReceipt)
        .values(
            room_id=graph["rooms"],
            tenant_id=graph["tenants"],
            org_id=graph["organizations"],
            actor_user_id=actor or graph["users"],
            member_period_id=period or graph["room_member_periods"],
            operation=operation,
            command_id=uuid4(),
            request_digest="d" * 64,
            digest_version="tenant-hmac-v1:0a0b0c0d",
        )
        .returning(RoomCommandReceipt.id)
    ).scalar_one()


def _supplement(graph: Graph, receipt_id: UUID) -> sa.Insert:
    return sa.insert(RoomSupplement).values(
        tenant_id=graph["tenants"],
        org_id=graph["organizations"],
        room_id=graph["rooms"],
        request_id=graph["room_requests"],
        task_id=graph["room_tasks"],
        assignment_id=graph["room_assignments"],
        requester_user_id=graph["users"],
        member_period_id=graph["room_member_periods"],
        receipt_id=receipt_id,
        body=f"Checked supplement {receipt_id.hex}",
        body_digest="b" * 64,
        policy_version="c" * 64,
        policy_semantic_digest="d" * 64,
        detector_version="common",
        placement="next_attempt",
        sequence_no=1,
    )


def _attempt(graph: Graph, supplement_id: UUID) -> sa.Insert:
    return sa.insert(RoomAssignment).values(
        tenant_id=graph["tenants"],
        org_id=graph["organizations"],
        room_id=graph["rooms"],
        request_id=graph["room_requests"],
        task_id=graph["room_tasks"],
        agent_id=graph["agents"],
        room_agent_id=graph["room_agents"],
        identity_mode="fixed",
        credential_subject_user_id=graph["users"],
        # A historical successor still pins the exact authorized supplement.
        attempt_no=2,
        is_current=False,
        status="completed",
        supplement_id=supplement_id,
    )


@pytest.fixture
def upgraded(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[RlsLab, Graph, Graph]]:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        with lab.admin.begin() as db:
            first = insert_work_graph(db, lab.tenant_a)
            foreign = insert_work_graph(db, lab.tenant_b)
        config = alembic_config(lab.admin_url)
        command.upgrade(config, TARGET)
        command.downgrade(config, BEFORE)
        with lab.admin.connect() as db:
            assert not sa.inspect(db).has_table("room_supplements")
            assert db.scalar(sa.select(sa.func.count(RoomAssignment.id))) == 2
        command.upgrade(config, TARGET)
        yield lab, first, foreign


def test_supplement_pins_command_requester_task_and_immutable_order(
    upgraded: tuple[RlsLab, Graph, Graph],
) -> None:
    lab, first, foreign = upgraded
    with lab.admin.begin() as db:
        sibling = insert_work_graph(db, lab.tenant_a, same_request=first)
        another = insert_work_graph(db, lab.tenant_a, same_room=first)
        db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert set(db.scalars(sa.select(RoomAssignment.supplement_id))) == {None}
        assert not db.scalar(sa.select(RoomSupplement.id).limit(1))
        assert (
            db.scalar(
                sa.text(
                    "SELECT pg_get_expr(indpred, indrelid) FROM pg_index "
                    "WHERE indexrelid = 'ix_room_supplement_review'::regclass"
                )
            )
            == "(review_required_at IS NOT NULL)"
        )
        receipt = _receipt(db, first)
        row = _supplement(first, receipt)
        _reject(db, row.values(tenant_id=foreign["tenants"]), "23514")
        _reject(db, row.values(request_id=another["room_requests"]), "23503")
        _reject(db, row.values(task_id=sibling["room_tasks"]), "23503")
        _reject(db, row.values(assignment_id=sibling["room_assignments"]), "23503")
        _reject(db, row.values(requester_user_id=foreign["users"]), "23514")
        _reject(db, row.values(member_period_id=foreign["room_member_periods"]), "23514")
        other_user = uuid4()
        db.execute(
            sa.insert(User).values(id=other_user, name="Member", email=f"{other_user}@test.invalid")
        )
        period = (
            sa.insert(RoomMemberPeriod)
            .values(
                room_id=first["rooms"], tenant_id=first["tenants"], org_id=first["organizations"]
            )
            .returning(RoomMemberPeriod.id)
        )
        other_period = db.execute(period.values(user_id=other_user)).scalar_one()
        previous_join = datetime.now(UTC) - timedelta(days=5)
        old_period = db.execute(
            period.values(
                user_id=first["users"],
                joined_at=previous_join,
                ended_at=previous_join + timedelta(days=1),
            )
        ).scalar_one()
        wrong_actor = _receipt(db, first, actor=other_user, period=other_period)
        _reject(db, row.values(receipt_id=wrong_actor), "23514")
        _reject(
            db,
            row.values(
                receipt_id=wrong_actor, requester_user_id=other_user, member_period_id=other_period
            ),
            "23514",
        )
        wrong_period = _receipt(db, first, period=old_period)
        _reject(db, row.values(receipt_id=wrong_period), "23514")
        _reject(db, row.values(receipt_id=wrong_period, member_period_id=old_period), "23514")
        _reject(db, row.values(receipt_id=_receipt(db, first, operation="room_post")), "23514")
        _reject(db, row.values(receipt_id=_receipt(db, foreign)), "23514")
        _reject(db, row.values(sequence_no=0), "23514")
        _reject(db, row.values(placement="unverified"), "23514")
        _reject(db, row.values(body_digest=""), "23514")
        _reject(db, row.values(placement="running"), "23514")
        _reject(db, row.values(placement="held"), "23514")
        _reject(db, row.values(source_run_id=first["conversation_runs"]), "23514")
        source = db.execute(row.returning(RoomSupplement.id)).scalar_one()
        _reject(db, row.values(sequence_no=2), "23505")
        next_receipt = _receipt(db, first)
        _reject(db, row.values(receipt_id=next_receipt), "23514")
        db.execute(row.values(receipt_id=next_receipt, sequence_no=2, placement="queued"))
        held = row.values(
            receipt_id=_receipt(db, first),
            sequence_no=3,
            placement="held",
            source_run_id=first["conversation_runs"],
            source_input_id=first["conversation_run_inputs"],
            branch_checkpoint_id="branch-one",
            interrupt_set_digest="a" * 64,
        )
        _reject(db, held.values(source_input_id=sibling["conversation_run_inputs"]), "23514")
        _reject(db, held.values(interrupt_set_digest=None), "23514")
        waiting = db.execute(held.returning(RoomSupplement.id)).scalar_one()
        mark = sa.update(RoomSupplement).where(RoomSupplement.id == waiting)
        _reject(db, mark.values(delivery_run_id=sibling["conversation_runs"]), "23514")
        _reject(db, mark.values(dispatched_model_call_id=uuid4()), "23514")
        db.execute(mark.values(review_required_at=datetime.now(UTC)))
        _reject(db, mark.values(review_required_at=None), "23514")
        executing = db.execute(
            _supplement(sibling, _receipt(db, sibling))
            .values(
                placement="running",
                source_run_id=sibling["conversation_runs"],
                source_input_id=sibling["conversation_run_inputs"],
            )
            .returning(RoomSupplement.id)
        ).scalar_one()
        acknowledge = sa.update(RoomSupplement).where(RoomSupplement.id == executing)
        _reject(db, acknowledge.values(confirmed_reply_digest="a" * 64), "23514")
        db.execute(
            acknowledge.values(
                dispatched_at=datetime.now(UTC),
                dispatched_run_id=sibling["conversation_runs"],
                dispatched_model_call_id=uuid4(),
            )
        )
        _reject(db, acknowledge.values(confirmed_reply_digest="Z" * 64), "23514")
        db.execute(acknowledge.values(confirmed_reply_digest="a" * 64))
        _reject(db, acknowledge.values(confirmed_reply_digest="b" * 64), "23514")
        change = sa.update(RoomSupplement).where(RoomSupplement.id == source)
        _reject(db, change.values(body="Replacement text"), "23514")
        _reject(db, _attempt(sibling, source), "23503")
        _reject(db, _attempt(another, source), "23503")
        _reject(db, _attempt(foreign, source), "23503")
        successor = db.execute(_attempt(first, source).returning(RoomAssignment.id)).scalar_one()
        consume = sa.update(RoomAssignment).where(RoomAssignment.id == successor)
        db.execute(consume.values(requester_supplement_consumed=True))
        _reject(db, consume.values(requester_supplement_consumed=False), "23514")
        _reject(db, consume.values(supplement_id=None), "23514")
        db.execute(
            sa.insert(RoomWorkCommand).values(
                tenant_id=first["tenants"],
                org_id=first["organizations"],
                room_id=first["rooms"],
                request_id=first["room_requests"],
                task_id=first["room_tasks"],
                actor_user_id=first["users"],
                expected_assignment_id=first["room_assignments"],
                client_request_id=uuid4(),
                operation="followup",
                status="applied",
                snapshot={},
            )
        )
    with pytest.raises(RuntimeError, match=TARGET):
        command.downgrade(alembic_config(lab.admin_url), BEFORE)
    with lab.admin.connect() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
        assert list(
            db.scalars(
                sa.select(RoomSupplement.sequence_no)
                .where(RoomSupplement.assignment_id == first["room_assignments"])
                .order_by(RoomSupplement.sequence_no)
            )
        ) == [1, 2, 3]


@pytest.fixture
def at_head(upgraded: tuple[RlsLab, Graph, Graph]) -> tuple[RlsLab, Graph, Graph]:
    command.upgrade(alembic_config(upgraded[0].admin_url), "head")
    return upgraded


async def test_supplement_tenant_rls_redacted_export_and_scoped_purge(
    at_head: tuple[RlsLab, Graph, Graph],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab, first, foreign = at_head
    for setting in ("data_root", "artifact_storage_dir", "upload_dir"):
        monkeypatch.setattr(settings, setting, str(tmp_path / setting))
    with lab.admin.begin() as db:
        for graph in (first, foreign):
            source = db.execute(
                _supplement(graph, _receipt(db, graph)).returning(RoomSupplement.id)
            ).scalar_one()
            db.execute(_attempt(graph, source))
        foreign_write = _supplement(foreign, _receipt(db, foreign)).values(sequence_no=2)
    engine = sa.create_engine(lab.app_url)
    try:
        with engine.begin() as db:
            assert db.scalar(
                sa.text(
                    "SELECT relrowsecurity AND relforcerowsecurity AND "
                    "NOT pg_has_role(relowner, 'MEMBER') "
                    "FROM pg_class WHERE oid = 'room_supplements'::regclass"
                )
            )
            assert not list(db.scalars(sa.select(RoomSupplement.id)))
            db.execute(
                sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                {"tenant": str(lab.tenant_a)},
            )
            assert list(db.scalars(sa.select(RoomSupplement.room_id))) == [first["rooms"]]
            with pytest.raises(IntegrityError) as denied, db.begin_nested():
                db.execute(foreign_write)
            assert getattr(denied.value.orig, "sqlstate", None) == "23514"
            db.execute(
                sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                {"tenant": str(lab.tenant_b)},
            )
            confirmation = db.begin_nested()
            db.execute(foreign_write)
            confirmation.rollback()
    finally:
        engine.dispose()
    async_engine = create_async_engine(async_url(lab.app_url))
    maker = async_sessionmaker(async_engine, expire_on_commit=False)
    try:
        target = tmp_path / "company.zip"
        async with platform_session("tenant_lifecycle.export", maker=maker) as reader:
            await reader.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            await write_archive(reader, lab.tenant_a, target)
        with ZipFile(target) as archive:
            data = archive.read("tables/room_supplements.jsonl")
            assert b"Checked supplement" not in data
            assert [
                (row["tenant_id"], row["body"]) for row in map(json.loads, data.splitlines())
            ] == [(str(lab.tenant_a), REDACTED)]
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
            assert list(db.scalars(sa.select(RoomSupplement.room_id))) == [foreign["rooms"]]
    finally:
        await async_engine.dispose()
