"""Bound tool dispatches per company, actor, resource and UTC minute."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "gw05_tool_limits"
down_revision = "ts01_tool_search_text"
branch_labels = None
depends_on = None

_WINDOWS = "tool_call_windows"
_SCOPE = "ck_emergency_stops_scope"


def upgrade() -> None:
    with op.batch_alter_table("resource_policies") as batch:
        batch.add_column(sa.Column("max_calls_per_minute", sa.Integer()))
        batch.create_check_constraint("ck_resource_policies_rate", "max_calls_per_minute > 0")
    op.create_table(
        _WINDOWS,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("resource_key", sa.String(120), nullable=False),
        sa.Column("minute", sa.DateTime(timezone=True), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_tool_call_windows_tenant", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "user_id", "resource_key", "minute", name="pk_tool_call_windows"
        ),
    )
    with op.batch_alter_table("emergency_stops") as batch:
        batch.add_column(sa.Column("resource_key", sa.String(120)))
        batch.drop_constraint(_SCOPE, type_="check")
        batch.create_check_constraint(
            _SCOPE, "scope_type IN ('agent', 'user', 'mcp_server', 'tool')"
        )
        batch.create_check_constraint(
            "ck_emergency_stops_tool", "(scope_type = 'tool') = (resource_key IS NOT NULL)"
        )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, _WINDOWS)):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, [_WINDOWS]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    with op.batch_alter_table("emergency_stops") as batch:
        batch.drop_constraint("ck_emergency_stops_tool", type_="check")
        batch.drop_constraint(_SCOPE, type_="check")
        batch.create_check_constraint(_SCOPE, "scope_type IN ('agent', 'user', 'mcp_server')")
        batch.drop_column("resource_key")
    op.drop_table(_WINDOWS)
    with op.batch_alter_table("resource_policies") as batch:
        batch.drop_constraint("ck_resource_policies_rate", type_="check")
        batch.drop_column("max_calls_per_minute")
