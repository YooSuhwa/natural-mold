"""Freeze the audience of peer metadata when the originating tool call is admitted."""

import sqlalchemy as sa

from alembic import op

revision = "i94_room_peer_summary"
down_revision = "i93_room_peer_replies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "room_peer_delegations",
        sa.Column("public_summary", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("room_peer_delegations", "public_summary")
