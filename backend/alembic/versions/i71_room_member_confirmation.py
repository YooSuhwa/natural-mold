"""Schedule existing rooms for membership confirmation at the current projection."""

import sqlalchemy as sa

from alembic import op

revision = "i71_room_member_confirmation"
down_revision = "i70_rooms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # Fail if a migration role cannot see every tenant under forced RLS.
        op.execute("SET LOCAL row_security = off")
    op.add_column("rooms", sa.Column("membership_check_at", sa.DateTime(timezone=True)))
    op.add_column("room_member_periods", sa.Column("confirmed_sources", sa.JSON(none_as_null=True)))
    op.execute("UPDATE rooms SET membership_check_at = CURRENT_TIMESTAMP WHERE deleted_at IS NULL")
    op.create_index(
        "ix_rooms_membership_check",
        "rooms",
        ["membership_check_at", "id"],
        postgresql_where=sa.text("membership_check_at IS NOT NULL"),
        sqlite_where=sa.text("membership_check_at IS NOT NULL"),
    )


def downgrade() -> None:
    # i70 resolves current permissions independently. Its recorded membership
    # intervals and expiry deadlines must survive removal of the confirmation queue.
    op.drop_index("ix_rooms_membership_check", table_name="rooms")
    op.drop_column("room_member_periods", "confirmed_sources")
    op.drop_column("rooms", "membership_check_at")
