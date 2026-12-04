"""Bind a private builder session to the original Room task for confirmed return."""

import sqlalchemy as sa

from alembic import op

revision = "i90_builder_room_return"
down_revision = "i89_room_route_verdict"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("builder_sessions") as batch:
        batch.add_column(sa.Column("room_return_task_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_builder_room_return",
            "room_tasks",
            ["room_return_task_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM builder_sessions WHERE room_return_task_id IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError("Restore a backup to downgrade builder sessions with Room return links.")
    with op.batch_alter_table("builder_sessions") as batch:
        batch.drop_constraint("fk_builder_room_return", type_="foreignkey")
        batch.drop_column("room_return_task_id")
