"""Adversarial links and competing attempts on the migrated PostgreSQL schema."""

from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from app.models import ConversationRun
from tests.authz.i06_rls_lab import rls_lab
from tests.integration.room_work_graph import WORK_TABLES, insert_work_graph


def _table(db: Connection, name: str) -> sa.Table:
    return sa.Table(name, sa.MetaData(), autoload_with=db, resolve_fks=False)


def _reject(db: Connection, statement: sa.Executable, state: str) -> str:
    with pytest.raises(IntegrityError) as error, db.begin_nested():
        db.execute(statement)
    assert getattr(error.value.orig, "sqlstate", None) == state
    diagnostics = getattr(error.value.orig, "diag", None)
    assert diagnostics is not None
    return diagnostics.constraint_name


def _row(db: Connection, table: sa.Table, row_id: UUID) -> dict:
    return dict(db.execute(sa.select(table).where(table.c.id == row_id)).mappings().one())


def test_work_graph_foreign_keys_reject_cross_organization_and_cross_room_links() -> None:
    with rls_lab() as lab, lab.admin.begin() as db:
        sibling = insert_work_graph(db, lab.tenant_a)
        other_org = insert_work_graph(db, lab.tenant_a)
        checked: set[str] = set()
        db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))

        def try_foreign_links(table: sa.Table, values: dict[str, Any]) -> None:
            # Try inserts before the original so neither dependent rows nor reused unique keys
            # can mask a missing foreign key. Both other rooms exist in this same tenant.
            _reject(
                db, table.insert().values({**values, "org_id": other_org["organizations"]}), "23503"
            )
            wrong_room = table.insert().values({**values, "room_id": sibling["rooms"]})
            if table.name == "room_execution_bindings":
                assert _reject(db, wrong_room, "23514") == "ck_room_binding_live_agent"
                wrong_agent = table.insert().values({**values, "agent_id": other_org["agents"]})
                assert _reject(db, wrong_agent, "23514") == "ck_room_binding_live_agent"
            elif table.name != "room_messages":
                _reject(db, wrong_room, "23503")
            if table.name == "room_question_waits":
                for key, value in (
                    ("target_user_id", other_org["users"]),
                    ("run_id", sibling["conversation_runs"]),
                ):
                    candidate = {**values, key: value, "interrupt_id": uuid4().hex}
                    _reject(db, table.insert().values(candidate), "23503")
            if table.name == "room_execution_bindings":
                _reject(
                    db,
                    table.insert().values({**values, "requester_user_id": other_org["users"]}),
                    "23503",
                )
            if table.name == "room_deliveries":
                mismatched_key = table.insert().values({**values, "delivery_key": uuid4().hex})
                assert _reject(db, mismatched_key, "23503") == "fk_room_delivery_input"
            if table.name == "room_assignment_runs":
                # A distinct physical run of the same requester, agent and hidden conversation
                # passes the run-scope checks. Only its exact claimed input distinguishes it.
                other_run = uuid4()
                db.execute(
                    sa.insert(ConversationRun).values(
                        id=other_run,
                        tenant_id=lab.tenant_a,
                        org_id=sibling["organizations"],
                        user_id=sibling["users"],
                        agent_id=sibling["agents"],
                        conversation_id=values["conversation_id"],
                        source="chat",
                        status="completed",
                        run_source="CHAT",
                    )
                )
                mismatched_run = table.insert().values({**values, "run_id": other_run})
                assert _reject(db, mismatched_run, "23503") == "fk_room_assignment_run_input"
            checked.add(table.name)

        insert_work_graph(db, lab.tenant_a, same_actor=sibling, before_insert=try_foreign_links)
        assert checked == set(WORK_TABLES)


def test_assignment_allows_history_and_one_current_attempt() -> None:
    with rls_lab() as lab, lab.admin.begin() as db:
        ids = insert_work_graph(db, lab.tenant_a)
        table = _table(db, "room_assignments")
        first = _row(db, table, ids[table.name])
        next_attempt = {**first, "id": uuid4(), "attempt_no": first["attempt_no"] + 1}
        # A different attempt number removes a false positive on the per-task sequence key.
        assert (
            _reject(db, table.insert().values(**next_attempt), "23505")
            == "uq_room_assignment_current"
        )
        db.execute(table.update().where(table.c.id == first["id"]).values(is_current=False))
        db.execute(table.insert().values(**next_attempt))
        assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 2
        assert db.scalars(sa.select(table.c.id).where(table.c.is_current)).all() == [
            next_attempt["id"]
        ]
        assert (
            _reject(
                db,
                table.insert().values({**next_attempt, "id": uuid4(), "is_current": False}),
                "23505",
            )
            == "uq_room_assignment_attempt"
        )

        tasks = _table(db, "room_tasks")
        task = uuid4()
        db.execute(
            tasks.insert().values(
                id=task,
                org_id=ids["organizations"],
                tenant_id=ids["tenants"],
                room_id=ids["rooms"],
                request_id=ids["room_requests"],
            )
        )
        competing = {
            **first,
            "id": uuid4(),
            "task_id": task,
            "binding_id": None,
            "status": "queued",
            "wait_reason": None,
        }
        db.execute(table.insert().values(competing))
        first_running = table.update().where(table.c.id == next_attempt["id"])
        db.execute(first_running.values(status="running", wait_reason=None))
        take_slot = table.update().where(table.c.id == competing["id"]).values(status="running")
        assert _reject(db, take_slot, "23505") == "uq_room_assignment_slot"
        db.execute(first_running.values(status="waiting", wait_reason="approval"))
        assert db.execute(take_slot).rowcount == 1


def test_inbox_and_physical_run_have_one_immutable_assignment() -> None:
    with rls_lab() as lab, lab.admin.begin() as db:
        ids = insert_work_graph(db, lab.tenant_a)
        messages = _table(db, "room_messages")
        edit = messages.update().where(messages.c.id == ids[messages.name])
        assert (
            _reject(db, edit.values(policy_semantic_digest="short"), "23514")
            == "ck_room_message_policy_semantics"
        )
        db.execute(edit.values(policy_semantic_digest="a" * 64))

        requests = _table(db, "room_requests")
        first_input = requests.c.initial_input_consumed
        assert db.scalar(sa.select(first_input).where(requests.c.id == ids[requests.name])) is False
        deliveries = _table(db, "room_deliveries")
        accepted = _row(db, deliveries, ids[deliveries.name])
        # A different delivery key cannot accept an inbox row for the second time.
        duplicate = {**accepted, "id": uuid4(), "delivery_key": uuid4().hex}
        assert _reject(db, deliveries.insert().values(duplicate), "23505") in {
            "uq_room_delivery_input",
            "uq_room_delivery_assignment_input",
        }
        runs = _table(db, "room_assignment_runs")
        physical = _row(db, runs, ids[runs.name])
        assert physical["turn_kind"] == "requester"
        physical = {key: value for key, value in physical.items() if runs.c[key].computed is None}
        duplicate = {
            **physical,
            "id": uuid4(),
            "request_run_number": physical["request_run_number"] + 1,
        }
        assert _reject(db, runs.insert().values(duplicate), "23505") in {
            "uq_room_assignment_run",
            "uq_room_assignment_run_input",
            "uq_room_assignment_run_approval",
        }
        for name, field, invariant in (
            ("room_execution_bindings", "generation", "ck_room_execution_bindings_immutable"),
            ("room_assignment_runs", "request_run_number", "ck_room_assignment_runs_immutable"),
        ):
            table = _table(db, name)
            change = table.update().where(table.c.id == ids[name]).values({field: 2})
            assert _reject(db, change, "23514") == invariant

        # Quota stops and unmeasured auxiliary calls remain visible after recovery.
        marked = runs.update().where(runs.c.id == ids[runs.name])
        assert (
            _reject(db, marked.values(turn_kind="automatic"), "23514")
            == "ck_room_assignment_runs_immutable"
        )
        assert (
            _reject(db, runs.insert().values({**duplicate, "turn_kind": "unknown"}), "23514")
            == "ck_room_run_turn_kind"
        )
        db.execute(marked.values(stop_code="quota_exceeded"))
        assert (
            _reject(db, marked.values(stop_code=None), "23514")
            == "ck_room_assignment_runs_immutable"
        )

        assert physical["unmeasured_aux_calls"] == 0
        counter = runs.c.unmeasured_aux_calls
        assert db.scalar(marked.values(unmeasured_aux_calls=counter + 1).returning(counter)) == 1
        assert (
            _reject(db, marked.values(unmeasured_aux_calls=counter - 1), "23514")
            == "ck_room_assignment_runs_immutable"
        )
        assert (
            _reject(db, runs.insert().values({**duplicate, "unmeasured_aux_calls": -1}), "23514")
            == "ck_room_run_unmeasured_calls"
        )
