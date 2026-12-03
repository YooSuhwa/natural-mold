"""Store the sender's disposition of a pending untargeted request."""

import sqlalchemy as sa

from alembic import op

revision = "i88_room_request_disposition"
down_revision = "i87_room_proposal_notice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("room_requests") as batch:
        batch.add_column(sa.Column("routing_disposition", sa.String(12), nullable=True))
        batch.create_check_constraint(
            "ck_room_request_disposition", "routing_disposition IN ('open','dismissed','canceled')"
        )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM room_requests WHERE routing_disposition IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError("Restore a backup to downgrade a database with routing dispositions.")
    with op.batch_alter_table("room_requests") as batch:
        batch.drop_constraint("ck_room_request_disposition", type_="check")
        batch.drop_column("routing_disposition")
