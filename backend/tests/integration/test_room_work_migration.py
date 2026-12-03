"""Exercise the i71 to i72 transition and Rooms execution tables as a non-owner role."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import ProgrammingError

from alembic import command
from app.config import settings
from app.models.approval_request import ApprovalRequest
from app.models.token_usage import TokenUsage
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor, _conversation  # noqa: PLC2701
from tests.integration.room_work_graph import WORK_TABLES, insert_work_graph
from tests.integration.test_room_schema_migration import _reject  # noqa: PLC2701

BEFORE = "i71_room_member_confirmation"
TARGET = "i72_room_work"
ADDED = {
    "rooms": {"spend_cap_usd": None, "work_generation": 0},
    "approval_requests": {"room_assignment_id": None, "room_resume_encrypted": None},
    "token_usages": {"room_id": None, "room_request_id": None, "room_assignment_id": None},
}


def _reflect(db: Connection, name: str) -> sa.Table:
    return sa.Table(name, sa.MetaData(), autoload_with=db, resolve_fks=False)


def _seed_i71(db: Connection, tenant: UUID) -> dict[str, UUID]:
    actor = _actor(db, tenant)
    rows = _conversation(db, actor)
    scope = {"org_id": rows.org, "tenant_id": rows.tenant}
    room, usage, approval = uuid4(), uuid4(), uuid4()
    db.execute(_reflect(db, "rooms").insert().values(id=room, user_id=rows.owner, **scope))
    db.execute(
        _reflect(db, "approval_requests")
        .insert()
        .values(
            id=approval,
            conversation_id=rows.conversation,
            run_id=rows.run,
            interrupt_id="historic",
            source="chat",
            namespace=[],
            args_digest="a" * 64,
            actions=[{"name": "historic_action"}],
            requester_user_id=rows.owner,
            decider_user_id=rows.owner,
            subject_user_id=rows.owner,
            expires_at=datetime(2027, 1, 2, tzinfo=UTC),
            **scope,
        )
    )
    db.execute(
        _reflect(db, "token_usages")
        .insert()
        .values(
            id=usage,
            conversation_id=rows.conversation,
            run_id=rows.run,
            agent_id=actor[3],
            model_name="historic-model",
            prompt_tokens=7,
            completion_tokens=4,
            total_tokens=11,
            estimated_cost=Decimal("0.000609"),
            caller_user_id=rows.owner,
            created_at=datetime(2026, 10, 1),
            **scope,
        )
    )
    return {
        "rooms": room,
        "conversations": rows.conversation,
        "conversation_runs": rows.run,
        "conversation_run_inputs": rows.queued_input,
        "approval_requests": approval,
        "token_usages": usage,
    }


def test_i72_preserves_i71_rows_and_refuses_lossy_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab() as lab:
        cfg = alembic_config(lab.admin_url)
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        command.downgrade(cfg, BEFORE)
        with lab.admin.begin() as db:
            old_tables = set(sa.inspect(db).get_table_names())
            legacy = _seed_i71(db, lab.tenant_a)
            # These queries select only the historical columns, in their original types.
            queries = {}
            for name, row_id in legacy.items():
                table = _reflect(db, name)
                queries[name] = sa.select(table).where(table.c.id == row_id)
            before = {name: db.execute(query).one() for name, query in queries.items()}

        for revision in (TARGET, BEFORE, TARGET):
            if revision == BEFORE:
                command.downgrade(cfg, revision)
            else:
                command.upgrade(cfg, revision)
            with lab.admin.connect() as db:
                assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == revision
                assert {name: db.execute(query).one() for name, query in queries.items()} == before
                expected_tables = old_tables | (set(WORK_TABLES) if revision == TARGET else set())
                assert set(sa.inspect(db).get_table_names()) == expected_tables
                for name, added_columns in ADDED.items():
                    table = _reflect(db, name)
                    if revision == BEFORE:
                        assert set(added_columns).isdisjoint(table.columns.keys())
                    else:
                        cols = [table.c[col] for col in added_columns]
                        query = sa.select(*cols).where(table.c.id == legacy[name])
                        assert db.execute(query).one() == tuple(added_columns.values())

        with lab.admin.begin() as db:
            rooms = _reflect(db, "rooms")
            existing = rooms.c.id == legacy["rooms"]
            db.execute(rooms.update().where(existing).values(spend_cap_usd=Decimal("2.50")))
        with pytest.raises(RuntimeError, match=TARGET):
            command.downgrade(cfg, BEFORE)
        with lab.admin.begin() as db:
            assert db.scalar(sa.select(rooms.c.spend_cap_usd).where(existing)) == Decimal("2.50")
            db.execute(rooms.update().where(existing).values(spend_cap_usd=None, work_generation=1))
        # A room can be archived and restored before its first assignment.
        with pytest.raises(RuntimeError, match=TARGET):
            command.downgrade(cfg, BEFORE)
        with lab.admin.begin() as db:
            assert db.scalar(sa.select(rooms.c.work_generation).where(existing)) == 1
            db.execute(rooms.update().where(existing).values(work_generation=0))
            graph = insert_work_graph(db, lab.tenant_b)
        with pytest.raises(RuntimeError, match=TARGET):
            command.downgrade(cfg, BEFORE)
        with lab.admin.connect() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
            for name in WORK_TABLES:
                table = _reflect(db, name)
                assert (
                    db.scalar(sa.select(table.c.id).where(table.c.id == graph[name])) == graph[name]
                )


def test_work_tables_force_tenant_isolation_on_reads_and_writes() -> None:
    with rls_lab() as lab:
        tenants = (lab.tenant_a, lab.tenant_b)
        with lab.admin.begin() as db:
            rows = [insert_work_graph(db, tenant) for tenant in tenants]
            tables = {name: _reflect(db, name) for name in WORK_TABLES}
        app = sa.create_engine(lab.app_url)
        try:
            with app.begin() as db:
                assert db.scalar(
                    sa.text(
                        "SELECT current_user = :role AND NOT rolsuper AND NOT rolbypassrls "
                        "FROM pg_roles WHERE rolname=current_user"
                    ),
                    {"role": lab.role},
                )
                flags = db.execute(
                    sa.text(
                        "SELECT relname, relrowsecurity AND relforcerowsecurity "
                        "AND NOT pg_has_role(relowner, 'MEMBER') FROM pg_class "
                        "WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:tables)"
                    ),
                    {"tables": list(WORK_TABLES)},
                )
                assert dict(flags.tuples().all()) == dict.fromkeys(WORK_TABLES, True)
                for table in tables.values():
                    assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 0
            for i, tenant in enumerate(tenants):
                with app.begin() as db:
                    db.execute(
                        sa.text("SELECT set_config('app.tenant_id', :id, true)"),
                        {"id": str(tenant)},
                    )
                    for name, table in tables.items():
                        assert set(db.scalars(sa.select(table.c.id))) == {rows[i][name]}
                        foreign = table.c.id == rows[1 - i][name]
                        change = table.update().where(foreign).values(id=table.c.id)
                        if name == "room_execution_bindings":
                            # i80 makes bindings immutable for the application role.
                            with pytest.raises(ProgrammingError) as error, db.begin_nested():
                                db.execute(change)
                            assert getattr(error.value.orig, "sqlstate", None) == "42501"
                            assert db.execute(table.delete().where(foreign)).rowcount == 0
                        else:
                            assert db.execute(change).rowcount == 0
                    messages = tables["room_messages"]
                    with pytest.raises(ProgrammingError) as error, db.begin_nested():
                        db.execute(
                            messages.update()
                            .where(messages.c.id == rows[i][messages.name])
                            .values(tenant_id=tenants[1 - i])
                        )
                    assert getattr(error.value.orig, "sqlstate", None) == "42501"
        finally:
            app.dispose()


def test_i72_approvals_and_usage_cannot_cross_room_or_request() -> None:
    with rls_lab() as lab, lab.admin.begin() as db:
        first = insert_work_graph(db, lab.tenant_a)
        sibling = insert_work_graph(db, lab.tenant_a, same_actor=first)
        foreign = insert_work_graph(db, lab.tenant_b)
        db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        scope = {"tenant_id": lab.tenant_a, "org_id": first["organizations"]}
        assigned = first["room_assignments"]
        pending = sa.insert(ApprovalRequest).values(
            id=uuid4(),
            room_assignment_id=assigned,
            conversation_id=first["conversations"],
            run_id=first["conversation_runs"],
            interrupt_id="protected-step",
            source="room",
            args_digest="a" * 64,
            decider_user_id=first["users"],
            subject_user_id=first["users"],
            expires_at=datetime(2027, 1, 2, tzinfo=UTC),
            **scope,
        )
        for invalid in (
            {"room_assignment_id": sibling["room_assignments"]},
            {"conversation_id": sibling["conversations"]},
            {"run_id": sibling["conversation_runs"]},
            {"tenant_id": lab.tenant_b, "org_id": foreign["organizations"]},
        ):
            _reject(db, pending.values(**invalid), "23503")
        _reject(db, pending.values(room_assignment_id=None), "23514")
        _reject(db, pending.values(source="chat"), "23514")
        _reject(db, pending.values(resumed_run_id=sibling["conversation_runs"]), "23503")
        db.execute(pending)

        posting = sa.insert(TokenUsage).values(
            room_id=first["rooms"],
            room_request_id=first["room_requests"],
            caller_user_id=first["users"],
            model_name="test",
            prompt_tokens=1,
            completion_tokens=2,
            total_tokens=3,
            **scope,
        )
        for invalid in (
            {"room_id": sibling["rooms"]},
            {"room_request_id": sibling["room_requests"]},
            {
                "room_assignment_id": sibling["room_assignments"],
                "run_id": sibling["conversation_runs"],
                "conversation_id": sibling["conversations"],
            },
            {"caller_user_id": foreign["users"]},
            {"tenant_id": lab.tenant_b, "org_id": foreign["organizations"]},
        ):
            _reject(db, posting.values(**invalid), "23503")
        _reject(db, posting.values(room_request_id=None), "23514")
        # Routing can be measured before an assignment exists. One physical run
        # can also have several separately measured auxiliary calls.
        db.execute(posting)
        measured = posting.values(
            room_assignment_id=assigned, conversation_id=first["conversations"]
        )
        for physical_id in ("run_id", "auxiliary_run_id"):
            _reject(db, measured.values({physical_id: sibling["conversation_runs"]}), "23503")
            _reject(
                db,
                measured.values({physical_id: first["conversation_runs"], "conversation_id": None}),
                "23514",
            )
        auxiliary = measured.values(auxiliary_run_id=first["conversation_runs"])
        db.execute(auxiliary)
        db.execute(auxiliary)
        assert (
            db.scalar(
                sa.select(sa.func.count())
                .select_from(TokenUsage)
                .where(TokenUsage.room_assignment_id == assigned)
            )
            == 2
        )
