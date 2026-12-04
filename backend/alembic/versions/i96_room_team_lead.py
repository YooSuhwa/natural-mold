"""Allow a room to select one of its local agent memberships as team lead."""

import sqlalchemy as sa

from alembic import op

revision = "i96_room_team_lead"
down_revision = "i95_room_peer_transcript"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "room_agents",
        sa.Column("is_team_lead", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "uq_room_agents_team_lead",
        "room_agents",
        ["room_id"],
        unique=True,
        postgresql_where=sa.text("is_team_lead"),
        sqlite_where=sa.text("is_team_lead"),
    )


def downgrade() -> None:
    op.drop_index("uq_room_agents_team_lead", table_name="room_agents")
    op.drop_column("room_agents", "is_team_lead")
