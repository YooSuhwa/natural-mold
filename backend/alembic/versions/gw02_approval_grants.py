"""Bind a decision to one call, its target and its account."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "gw02_approval_grants"
down_revision = "gw01_tool_call_names"
branch_labels = None
depends_on = None

_TABLE = "approval_grants"
_TOOLS = ("mcp_tools", "tools")


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid()),
        sa.Column("approval_request_id", sa.Uuid(), nullable=False),
        sa.Column("action_index", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("tool_call_id", sa.String(255), nullable=False),
        sa.Column("resource_key", sa.String(120), nullable=False),
        sa.Column("call_name", sa.String(128), nullable=False),
        sa.Column("args_digest", sa.String(64), nullable=False),
        sa.Column("risk_tier", sa.SmallInteger(), nullable=False),
        sa.Column("definition_fingerprint", sa.String(64)),
        sa.Column("destination_fingerprint", sa.String(64)),
        sa.Column("connection_ref", sa.String(80)),
        sa.Column("connection_revision", sa.String(64)),
        sa.Column("policy_hash", sa.String(64)),
        sa.Column("subject_user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(12), server_default="pending", nullable=False),
        sa.Column("invalid_reason", sa.String(40)),
        sa.Column("consumed_run_id", sa.Uuid()),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_approval_grants"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_approval_grants_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["approval_request_id"],
            ["approval_requests.id"],
            name="fk_approval_grants_request",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["conversation_runs.id"],
            name="fk_approval_grants_run_id_conversation_runs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["subject_user_id"],
            ["users.id"],
            name="fk_approval_grants_subject_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["consumed_run_id"],
            ["conversation_runs.id"],
            name="fk_approval_grants_consumed_run",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
            name="fk_approval_grants_decided_by_users",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "approval_request_id", "action_index", name="uq_approval_grants_action"
        ),
        sa.UniqueConstraint("approval_request_id", "tool_call_id", name="uq_approval_grants_call"),
        sa.CheckConstraint("risk_tier BETWEEN 0 AND 3", name="ck_approval_grants_tier"),
        sa.CheckConstraint(
            "status IN ('pending','approved','edited','rejected',"
            "'consumed','invalidated','expired')",
            name="ck_approval_grants_status",
        ),
        sa.CheckConstraint(
            "(status = 'consumed') = (consumed_at IS NOT NULL)", name="ck_approval_grants_consumed"
        ),
    )
    op.create_index("ix_approval_grants_run_call", _TABLE, ["run_id", "tool_call_id"])
    for table in _TOOLS:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("risk_tier", sa.SmallInteger()))
            batch.add_column(sa.Column("risk_tier_fingerprint", sa.String(64)))
            batch.create_check_constraint(f"ck_{table}_risk_tier", "risk_tier BETWEEN 0 AND 3")
    with op.batch_alter_table("resource_policies") as batch:
        batch.add_column(
            sa.Column("preapprove_tier3", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch.add_column(sa.Column("preapproved_fingerprint", sa.String(64)))
        batch.create_check_constraint(
            "ck_resource_policies_preapprove_tool",
            "NOT preapprove_tier3 OR (preapproved_fingerprint IS NOT NULL AND org_id IS NULL "
            "AND resource_key NOT LIKE 'mcp_server:%' AND resource_key NOT IN "
            "('builtin:execute_in_skill', 'builtin:task', 'builtin:start_async_task', "
            "'builtin:update_async_task', 'builtin:cancel_async_task'))",
        )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, _TABLE)):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, [_TABLE]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    with op.batch_alter_table("resource_policies") as batch:
        batch.drop_constraint("ck_resource_policies_preapprove_tool", type_="check")
        batch.drop_column("preapproved_fingerprint")
        batch.drop_column("preapprove_tier3")
    for table in _TOOLS:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f"ck_{table}_risk_tier", type_="check")
            batch.drop_column("risk_tier_fingerprint")
            batch.drop_column("risk_tier")
    op.drop_table(_TABLE)
