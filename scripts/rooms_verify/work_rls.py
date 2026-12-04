"""Exercise the migrated Rooms work policies through the API's unprivileged PG login."""

# ruff: noqa: S101 -- assertions are acceptance criteria.
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from room_rls import verify_policy_catalog

from app.migrations.org_authz_v1.contracts import TENANT as BOOTSTRAP_COMPANY

WORK_TABLES = (
    "room_messages",
    "room_requests",
    "room_tasks",
    "room_assignments",
    "room_execution_bindings",
    "room_deliveries",
    "room_assignment_runs",
    "room_question_waits",
    "room_work_commands",
    "room_router_calls",
)
TAGGED = {
    "token_usages": {"room_id", "room_request_id", "room_assignment_id"},
    "approval_requests": {"room_assignment_id", "room_resume_encrypted"},
}


def _counts(db: psycopg.Connection, room_id: UUID, assignment_ids: list[UUID]) -> dict[str, int]:
    counts = {}
    for table in (*WORK_TABLES, "token_usages"):
        query = sql.SQL("SELECT count(*) FROM {} WHERE room_id = %s").format(sql.Identifier(table))
        row = db.execute(query, (room_id,)).fetchone()
        assert row is not None
        counts[table] = row[0]
    approvals = db.execute(
        "SELECT count(*) FROM approval_requests WHERE room_assignment_id = ANY(%s::uuid[])",
        (assignment_ids,),
    ).fetchone()
    assert approvals is not None
    counts["approval_requests"] = approvals[0]
    return counts


def verify_work_rls(
    app_dsn: str, tenant_id: UUID, room_id: UUID, requester_id: UUID | None = None
) -> dict[str, object]:
    """Use one connection across tenant, unbound and foreign scopes, rolling back every write."""
    assert tenant_id != BOOTSTRAP_COMPANY, "The fixture needs its own company"
    with psycopg.connect(app_dsn, autocommit=True, connect_timeout=5) as db:
        tables = (*WORK_TABLES, *TAGGED)
        role = verify_policy_catalog(db, tables)
        # Some scenarios produce no approval or router row. Check that even empty tables
        # enforce the very same tenant predicate we exercise on a populated request below.
        policies = db.execute(
            "SELECT DISTINCT cmd, qual, with_check FROM pg_policies "
            "WHERE schemaname = 'public' AND policyname = 'tenant_boundary' "
            "AND tablename = ANY(%s)",
            (list(tables),),
        ).fetchall()
        assert len(policies) == 1, "Work tables differ from the request's read and write policy"
        command, using, with_check = policies[0]
        assert command == "ALL", "The tenant policy does not cover every command"
        assert using, "No tenant read predicate"
        assert with_check, "No tenant write predicate"
        for table, required in TAGGED.items():
            columns = db.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s",
                (table,),
            ).fetchall()
            assert required <= {name for (name,) in columns}, f"Missing Rooms columns on {table}"

        set_tenant = "SELECT set_config('app.tenant_id', %s, true)"
        set_user = "SELECT set_config('app.user_id', %s, true)"
        with db.transaction(force_rollback=True):
            db.execute(set_tenant, (str(tenant_id),))
            if requester_id is None:
                row = db.execute(
                    "SELECT requester_user_id FROM room_requests WHERE room_id = %s "
                    "ORDER BY created_at, id LIMIT 1",
                    (room_id,),
                ).fetchone()
                assert row, "No admitted request for this room"
                requester_id = row[0]
            db.execute(set_user, (str(requester_id),))
            request = db.execute(
                """
                SELECT r.id, r.auto_run_streak
                FROM room_requests r JOIN room_tasks t ON t.request_id = r.id
                JOIN room_assignments a ON (a.task_id, a.request_id) = (t.id, r.id)
                WHERE r.tenant_id = %s AND r.requester_user_id = %s AND r.room_id = %s
                AND t.room_id = r.room_id AND a.room_id = r.room_id
                ORDER BY r.created_at, r.id LIMIT 1 FOR UPDATE OF r
                """,
                (tenant_id, requester_id, room_id),
            ).fetchone()
            assert request, "The requester cannot read the admitted root, task and assignment"
            root, streak = request
            assignment_ids = [
                row[0]
                for row in db.execute(
                    "SELECT id FROM room_assignments WHERE room_id = %s", (room_id,)
                )
            ]
            own = _counts(db, room_id, assignment_ids)
            with db.transaction(force_rollback=True):
                changed = db.execute(
                    "UPDATE room_requests SET auto_run_streak = auto_run_streak + 1 "
                    "WHERE id = %s RETURNING auto_run_streak",
                    (root,),
                ).fetchone()
                assert changed == (streak + 1,), "Requester write did not reach its own root"
            assert db.execute(
                "SELECT auto_run_streak FROM room_requests WHERE id = %s", (root,)
            ).fetchone() == (streak,), "Rolled-back proof changed the request"
            try:
                with db.transaction():
                    db.execute(
                        "UPDATE room_requests SET tenant_id = %s WHERE id = %s",
                        (BOOTSTRAP_COMPANY, root),
                    )
            except InsufficientPrivilege as denied:
                if "row-level security" not in str(denied):
                    raise AssertionError("Foreign tenant write denied outside RLS") from denied
            else:
                raise AssertionError("RLS accepted moving an owned request into a foreign company")

        empty = dict.fromkeys(own, 0)
        assert _counts(db, room_id, assignment_ids) == empty, "Tenant scope survived rollback"
        with db.transaction(force_rollback=True):
            db.execute(set_tenant, (str(BOOTSTRAP_COMPANY),))
            db.execute(set_user, (str(requester_id),))
            assert db.execute(
                "SELECT id FROM tenants WHERE id = %s", (BOOTSTRAP_COMPANY,)
            ).fetchone() == (BOOTSTRAP_COMPANY,), "The foreign company must exist"
            assert _counts(db, room_id, assignment_ids) == empty, "Foreign work or usage visible"
            rejected = db.execute("UPDATE room_requests SET id = id WHERE id = %s", (root,))
            assert rejected.rowcount == 0, "Foreign update reached another company's request"

        return {
            "postgres_version": db.info.server_version,
            "application_role": role,
            "forced_tables": sorted(tables),
            "same_read_and_write_predicates_as_request": True,
            "verified_tag_columns": {table: sorted(columns) for table, columns in TAGGED.items()},
            "own_room_rows": own,
            "own_request_update_rolled_back": True,
            "unbound_rows": 0,
            "foreign_company_rows": 0,
            "foreign_update_count": rejected.rowcount,
            "cross_company_retag_sqlstate": InsufficientPrivilege.sqlstate,
        }
