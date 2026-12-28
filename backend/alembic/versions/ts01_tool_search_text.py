"""Index approved tool descriptions and pin selected tools per agent."""

import sqlalchemy as sa

from alembic import op

revision = "ts01_tool_search_text"
down_revision = "gw04_connection_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("mcp_tools", "tools"):
        op.add_column(table, sa.Column("search_text", sa.String(300)))
    for table in ("agent_tools", "agent_mcp_tools"):
        op.add_column(
            table, sa.Column("pinned", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    for table in ("agent_mcp_tools", "agent_tools"):
        op.drop_column(table, "pinned")
    for table in ("tools", "mcp_tools"):
        op.drop_column(table, "search_text")
