"""Limit the Rooms application role to its data operations on existing installations."""

import logging

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_activation import app_role

revision = "i80_room_table_grants"
down_revision = "i79_room_instruction_files"
branch_labels = None
depends_on = None

_INSERT_DELETE = (
    "room_assignment_status_outbox",
    "room_execution_bindings",
    "room_file_publications",
    "room_instruction_files",
    "room_message_file_outputs",
    "room_message_files",
)

# UPDATE also covers SELECT FOR UPDATE and the nullable foreign keys detached by company purge.
_UPDATE = (
    "room_agents",
    "room_assignment_results",
    "room_assignment_runs",
    "room_assignments",
    "room_command_receipts",
    "room_deliveries",
    "room_events",
    "room_file_candidates",
    "room_file_objects",
    "room_file_versions",
    "room_instruction_versions",
    "room_member_periods",
    "room_message_versions",
    "room_messages",
    "room_question_waits",
    "room_requests",
    "room_router_calls",
    "room_supplements",
    "room_tasks",
    "room_work_commands",
    "rooms",
)

_SEQUENCE = "room_assignment_status_outbox_seq_seq"
_LOGGER = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    db = op.get_bind()
    if db.dialect.name != "postgresql":
        return

    quote = db.dialect.identifier_preparer.quote_identifier
    schema = quote(str(db.scalar(sa.text("SELECT current_schema()"))))
    tables = ", ".join(f"{schema}.{quote(name)}" for name in _INSERT_DELETE + _UPDATE)
    updated = ", ".join(f"{schema}.{quote(name)}" for name in _UPDATE)
    sequence = f"{schema}.{quote(_SEQUENCE)}"
    role = app_role(db)
    grantees = f"PUBLIC, {quote(role)}" if role else "PUBLIC"
    db.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {tables} FROM {grantees}")
    db.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON SEQUENCE {sequence} FROM {grantees}")
    if role is None:
        return

    db.exec_driver_sql(f"GRANT SELECT, INSERT, DELETE ON TABLE {tables} TO {quote(role)}")
    db.exec_driver_sql(f"GRANT UPDATE ON TABLE {updated} TO {quote(role)}")
    db.exec_driver_sql(f"GRANT USAGE ON SEQUENCE {sequence} TO {quote(role)}")

    # TRUNCATE applies to the whole table without evaluating row policies. Other unexpected
    # privileges are reported to the operator who owns the deployment's shared role grants.
    excess = db.execute(
        sa.text("""
            SELECT c.relname, CASE WHEN c.relkind IN ('r','p')
                THEN has_table_privilege(:role, c.oid, 'TRUNCATE') ELSE false END AS can_truncate
            FROM pg_class c
            WHERE c.relnamespace = current_schema()::regnamespace AND (
                (c.relname::text = ANY(CAST(:tables AS text[])) AND (
                    has_table_privilege(:role, c.oid, 'TRUNCATE, TRIGGER, REFERENCES,
                        SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION,
                        UPDATE WITH GRANT OPTION, DELETE WITH GRANT OPTION')
                    OR has_any_column_privilege(:role, c.oid, 'REFERENCES, SELECT WITH GRANT OPTION,
                        INSERT WITH GRANT OPTION, UPDATE WITH GRANT OPTION')
                    OR (c.relname::text = ANY(CAST(:without_update AS text[]))
                        AND has_any_column_privilege(:role, c.oid, 'UPDATE'))
                )) OR (c.relname = :sequence AND has_sequence_privilege(:role, c.oid,
                    'SELECT, UPDATE, USAGE WITH GRANT OPTION'))
            ) ORDER BY c.relname
        """),
        {
            "role": role,
            "tables": list(_INSERT_DELETE + _UPDATE),
            "without_update": list(_INSERT_DELETE),
            "sequence": _SEQUENCE,
        },
    ).all()
    unsafe = [row.relname for row in excess if row.can_truncate]
    if unsafe:
        raise RuntimeError(
            f"Role {role!r} retains TRUNCATE on {', '.join(unsafe)}. "
            "Revoke the inherited privilege on these Rooms tables and retry the migration."
        )
    if excess:
        _LOGGER.warning(
            "Rooms application role %r retains additional inherited privileges on %s",
            role,
            ", ".join(row.relname for row in excess),
        )


def downgrade() -> None:
    """The i79 application uses the same operations. Keep the narrowed object grants."""
