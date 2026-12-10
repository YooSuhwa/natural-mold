"""Index revision lookup for bounded Room history windows."""

from alembic import op

revision = "i84_room_history_seek"
down_revision = "i83_room_read_positions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in ("message", "origin"):
        op.create_index(
            f"ix_room_event_{column}_seq", "room_events", ["room_id", f"{column}_id", "seq"]
        )


def downgrade() -> None:
    for column in ("origin", "message"):
        op.drop_index(f"ix_room_event_{column}_seq", table_name="room_events")
