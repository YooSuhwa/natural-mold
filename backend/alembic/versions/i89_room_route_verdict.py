"""Keep the original requester-only routing verdict for idempotent routing."""

import sqlalchemy as sa

from alembic import op

revision = "i89_room_route_verdict"
down_revision = "i88_room_request_disposition"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("room_requests", sa.Column("routing_verdict", sa.JSON(none_as_null=True)))


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM room_requests WHERE routing_verdict IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError("Restore a backup to downgrade a database with routing verdicts.")
    op.drop_column("room_requests", "routing_verdict")
