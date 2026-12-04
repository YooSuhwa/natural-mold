"""Bind the delivered peer result and cap thread question visibility at admission."""

import sqlalchemy as sa

from alembic import op

revision = "i95_room_peer_transcript"
down_revision = "i94_room_peer_summary"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("room_peer_delegations", sa.Column("reply_result_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_room_peer_reply_result",
        "room_peer_delegations",
        "room_assignment_results",
        ["reply_result_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column(
        "room_peer_delegations",
        sa.Column("public_question", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("room_peer_delegations", "public_question")
    op.drop_constraint("fk_room_peer_reply_result", "room_peer_delegations", type_="foreignkey")
    op.drop_column("room_peer_delegations", "reply_result_id")
