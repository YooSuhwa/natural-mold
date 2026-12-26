import sqlalchemy as sa

from alembic import op

revision = "c448_mcp_call_timeout"
down_revision = "c7119_agent_avatar_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mcp_servers", sa.Column("call_timeout_seconds", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_mcp_servers_call_timeout_seconds",
        "mcp_servers",
        "call_timeout_seconds BETWEEN 1 AND 300",
    )


def downgrade() -> None:
    op.drop_constraint("ck_mcp_servers_call_timeout_seconds", "mcp_servers", type_="check")
    op.drop_column("mcp_servers", "call_timeout_seconds")
