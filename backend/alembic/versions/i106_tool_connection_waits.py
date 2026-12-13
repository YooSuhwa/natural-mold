"""Hold chat requests until the tool connection they need is in place."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i106_tool_connection_waits"
down_revision = "i105_email_verify_attempts"
branch_labels = None
depends_on = None

_WAITS = "tool_connection_waits"
_LINKS = "tool_connection_wait_credentials"
_TABLES = (_WAITS, _LINKS)
_ACTIVE = "status IN ('waiting','verifying','continuing')"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(value) for value in values)})"


def upgrade() -> None:
    op.create_table(
        _WAITS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("target_kind", sa.String(16), nullable=False),
        sa.Column(
            "input_id",
            sa.Uuid(),
            sa.ForeignKey("conversation_run_inputs.id", ondelete="CASCADE"),
        ),
        sa.Column(
            "source_run_id", sa.Uuid(), sa.ForeignKey("conversation_runs.id", ondelete="CASCADE")
        ),
        sa.Column("slots", sa.JSON()),
        sa.Column("requirements", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("check_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("transient_streak", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("submit_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_outcome", sa.String(24)),
        sa.Column("available_at", sa.DateTime(), nullable=False),
        sa.Column("lease_until", sa.DateTime()),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("last_checked_at", sa.DateTime()),
        sa.Column("continuation", sa.String(24)),
        sa.Column("continuation_input_id", sa.Uuid()),
        sa.Column("continuation_run_id", sa.Uuid()),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=f"fk_{_WAITS}_tenant", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "tenant_id"],
            ["organizations.id", "organizations.tenant_id"],
            name=f"fk_{_WAITS}_org_tenant",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            _in("target_kind", ("input", "retry", "checkpoint")), name="ck_tool_conn_wait_kind"
        ),
        sa.CheckConstraint(
            _in(
                "status",
                (
                    "waiting",
                    "verifying",
                    "continuing",
                    "released",
                    "superseded",
                    "canceled",
                    "expired",
                ),
            ),
            name="ck_tool_conn_wait_status",
        ),
        sa.CheckConstraint(
            "last_outcome IS NULL OR "
            + _in("last_outcome", ("unresolved", "check_unavailable", "continue_unavailable")),
            name="ck_tool_conn_wait_outcome",
        ),
        sa.CheckConstraint(
            "continuation IS NULL OR "
            + _in(
                "continuation",
                (
                    "dispatched",
                    "retry_submitted",
                    "resumed",
                    "awaiting_other_slots",
                    "rolled_back",
                ),
            ),
            name="ck_tool_conn_wait_continuation",
        ),
        sa.CheckConstraint(
            "(target_kind = 'input' AND input_id IS NOT NULL AND source_run_id IS NULL "
            "AND slots IS NULL) OR "
            "(target_kind = 'retry' AND input_id IS NOT NULL AND source_run_id IS NOT NULL "
            "AND slots IS NULL) OR "
            "(target_kind = 'checkpoint' AND input_id IS NULL AND source_run_id IS NOT NULL "
            "AND slots IS NOT NULL)",
            name="ck_tool_conn_wait_target",
        ),
        sa.CheckConstraint(
            "status <> 'released' OR continuation IS NOT NULL",
            name="ck_tool_conn_wait_released",
        ),
        sa.CheckConstraint(
            "check_seq >= 0 AND transient_streak >= 0 AND submit_failures >= 0",
            name="ck_tool_conn_wait_counters",
        ),
    )
    held_input = sa.text(f"target_kind IN ('input','retry') AND {_ACTIVE}")
    held_run = sa.text(f"target_kind = 'checkpoint' AND {_ACTIVE}")
    due = sa.text("status IN ('verifying','continuing')")
    active = sa.text(_ACTIVE)
    op.create_index(
        "uq_tool_conn_wait_active_input",
        _WAITS,
        ["input_id"],
        unique=True,
        postgresql_where=held_input,
        sqlite_where=held_input,
    )
    op.create_index(
        "uq_tool_conn_wait_active_run",
        _WAITS,
        ["source_run_id"],
        unique=True,
        postgresql_where=held_run,
        sqlite_where=held_run,
    )
    op.create_index(
        "ix_tool_conn_wait_due",
        _WAITS,
        ["tenant_id", "status", "available_at"],
        postgresql_where=due,
        sqlite_where=due,
    )
    op.create_index(
        "ix_tool_conn_wait_expiry",
        _WAITS,
        ["tenant_id", "expires_at"],
        postgresql_where=active,
        sqlite_where=active,
    )
    op.create_index("ix_tool_conn_wait_user", _WAITS, ["user_id", "org_id", "status"])
    op.create_index("ix_tool_conn_wait_conversation", _WAITS, ["conversation_id", "status"])
    op.create_index("ix_tool_conn_wait_input", _WAITS, ["input_id"])
    op.create_index("ix_tool_conn_wait_source_run", _WAITS, ["source_run_id"])
    op.create_table(
        _LINKS,
        sa.Column(
            "wait_id",
            sa.Uuid(),
            sa.ForeignKey(f"{_WAITS}.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("credential_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=f"fk_{_LINKS}_tenant", ondelete="RESTRICT"
        ),
    )
    op.create_index("ix_tool_conn_wait_credential", _LINKS, ["tenant_id", "credential_id"])
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        quote = db.dialect.identifier_preparer.quote_identifier
        role = app_role(db)
        for table in _TABLES:
            for statement in create_policy_sql(quote, table_policy(quote, table)):
                db.exec_driver_sql(statement)
            if settings.db_rls_enabled:
                for statement in enable_sql(quote, (table,)):
                    db.exec_driver_sql(statement)
            if role:
                db.exec_driver_sql(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(table)} TO {quote(role)}"
                )


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("SET LOCAL row_security = off")
        db.exec_driver_sql(f"LOCK TABLE {_WAITS} IN ACCESS EXCLUSIVE MODE")
    if db.scalar(sa.text(f"SELECT 1 FROM {_WAITS} WHERE {_ACTIVE} LIMIT 1")):
        raise RuntimeError(
            "Release the active tool connection waits before downgrading "
            "i106_tool_connection_waits."
        )
    op.drop_table(_LINKS)
    op.drop_table(_WAITS)
