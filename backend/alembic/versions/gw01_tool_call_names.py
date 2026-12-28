"""Store model-facing names and old checkpoint aliases on agent bindings."""

import sqlalchemy as sa

from alembic import op
from app.migrations.tool_call_names import backfill

revision = "gw01_tool_call_names"
down_revision = "r01_llm_routes"
branch_labels = None
depends_on = None

_TABLES = ("agent_tools", "agent_mcp_tools")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("call_name", sa.String(64)))
        op.add_column(
            table, sa.Column("call_aliases", sa.JSON(), nullable=False, server_default="[]")
        )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("SET LOCAL app.scope = 'platform'")
    backfill(bind, apply=True)


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "call_aliases")
        op.drop_column(table, "call_name")
