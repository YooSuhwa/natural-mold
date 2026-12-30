"""Pin the conversation state a share link publishes.

Revision ID: sh01_share_snapshot
Revises: p01_paid_route_closed
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sh01_share_snapshot"
down_revision = "p01_paid_route_closed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL row_security = off")
    op.add_column("share_links", sa.Column("checkpoint_id", sa.String(64), nullable=True))
    op.add_column("share_links", sa.Column("snapshot_title", sa.String(200), nullable=True))
    op.add_column("share_links", sa.Column("snapshot_at", sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE share_links SET snapshot_title = conversations.title FROM conversations "
        "WHERE conversations.id = share_links.conversation_id"
    )


def downgrade() -> None:
    op.drop_column("share_links", "snapshot_at")
    op.drop_column("share_links", "snapshot_title")
    op.drop_column("share_links", "checkpoint_id")
