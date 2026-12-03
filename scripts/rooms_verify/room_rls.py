"""Check the deployed Rooms policies with the same DB login as the running API."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this test.

from uuid import UUID, uuid4

import psycopg
from psycopg.errors import InsufficientPrivilege

TABLES = (
    "rooms",
    "room_agents",
    "room_instruction_versions",
    "room_file_versions",
    "room_member_periods",
)


def verify_policy_catalog(db: psycopg.Connection, tables: tuple[str, ...]) -> str:
    """Assert PostgreSQL 16, an unprivileged app role and one forced policy per table."""
    role = db.execute("""
        SELECT current_user, rolsuper, rolbypassrls,
               has_schema_privilege(current_user, 'public', 'CREATE')
        FROM pg_roles WHERE rolname = current_user
    """).fetchone()
    assert role, "Missing application DB role"
    assert role[1:] == (False, False, False), "Unsafe application DB role"
    assert db.info.server_version // 10000 == 16, "Expected PostgreSQL 16"
    policies = db.execute(
        """
        SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity
               AND NOT pg_has_role(c.relowner, 'MEMBER')
               AND has_table_privilege(c.oid, 'SELECT')
               AND has_table_privilege(c.oid, 'INSERT')
               AND has_table_privilege(c.oid, 'UPDATE')
               AND has_table_privilege(c.oid, 'DELETE')
               AND array_agg(p.polname::text) = ARRAY['tenant_boundary']
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_policy p ON p.polrelid = c.oid
        WHERE n.nspname = 'public' AND c.relname = ANY(%s)
        GROUP BY c.oid
    """,
        (list(tables),),
    ).fetchall()
    assert dict(policies) == dict.fromkeys(tables, True), "Room table role/policy mismatch"
    return role[0]


def verify_room_rls(app_dsn: str, room_id: str, tenant_id: str) -> dict[str, object]:
    room, company = UUID(str(room_id)), UUID(str(tenant_id))
    with psycopg.connect(app_dsn, autocommit=True, connect_timeout=5) as db:
        role = verify_policy_catalog(db, TABLES)

        lookup = "SELECT org_id, user_id FROM rooms WHERE id = %s AND tenant_id = %s"
        owner_period = """
            SELECT id FROM room_member_periods
            WHERE room_id = %s AND user_id = %s AND ended_at IS NULL
        """
        insert = "INSERT INTO rooms (id, tenant_id, org_id, user_id) VALUES (%s, %s, %s, %s)"
        set_tenant = "SELECT set_config('app.tenant_id', %s, true)"
        with db.transaction(force_rollback=True):
            db.execute(set_tenant, (str(company),))
            row = db.execute(lookup, (room, company)).fetchone()
            assert row, "Expected an API-created room visible in its company context"
            org, owner = row
            assert len(db.execute(owner_period, (room, owner)).fetchall()) == 1, (
                "Missing owner period"
            )
            values = (uuid4(), company, org, owner)
            db.execute(insert, values)

        # The very same connection sees no rows once the transaction-local company resets.
        assert db.execute(lookup, (room, company)).fetchone() is None, "Tenant context leaked"
        assert db.execute(owner_period, (room, owner)).fetchone() is None, (
            "Membership context leaked"
        )
        with db.transaction(force_rollback=True):
            db.execute(set_tenant, (str(uuid4()),))
            assert db.execute(lookup, (room, company)).fetchone() is None, "Foreign room visible"
            assert db.execute(owner_period, (room, owner)).fetchone() is None, (
                "Foreign member visible"
            )
            update = db.execute("UPDATE rooms SET id = id WHERE id = %s", (room,))
            assert update.rowcount == 0, "Foreign update reached a room"
            try:
                with db.transaction():
                    db.execute(insert, values)
            except InsufficientPrivilege as denied:
                if "row-level security" not in str(denied):
                    raise AssertionError("Foreign insert denied outside RLS") from denied
            else:
                raise AssertionError("RLS allowed a foreign room insertion")

        return {
            "postgres_version": db.info.server_version,
            "application_role": role,
            "forced_tables": sorted(TABLES),
            "own_room_and_owner_period": True,
            "transaction_local_context_reset": True,
            "foreign_scope_room_and_owner_period_hidden": True,
            "foreign_update_count": update.rowcount,
            "foreign_insert_sqlstate": InsufficientPrivilege.sqlstate,
        }
