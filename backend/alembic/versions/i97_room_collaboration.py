"""Index durable collaboration plans which need to start or settle their next step."""

import sqlalchemy as sa

from alembic import op

revision = "i97_room_collaboration"
down_revision = "i96_room_team_lead"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("room_requests", sa.Column("plan_state", sa.String(12)))
    op.add_column("room_requests", sa.Column("plan_next_check_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_room_request_plan_state",
        "room_requests",
        "plan_state IN ('running','completed','stopped')",
    )
    op.create_index(
        "ix_room_request_plan_due",
        "room_requests",
        ["plan_next_check_at", "id"],
        postgresql_where=sa.text("plan_state = 'running'"),
        sqlite_where=sa.text("plan_state = 'running'"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM room_requests WHERE plan_state IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError(
            "Retain collaboration plans and their execution state before downgrading Rooms."
        )
    op.drop_index("ix_room_request_plan_due", table_name="room_requests")
    op.drop_constraint("ck_room_request_plan_state", "room_requests", type_="check")
    op.drop_column("room_requests", "plan_next_check_at")
    op.drop_column("room_requests", "plan_state")
