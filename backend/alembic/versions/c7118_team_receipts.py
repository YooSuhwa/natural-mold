import sqlalchemy as sa

from alembic import op

revision = "c7118_team_receipts"
down_revision = "c7118_team_messages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("team_tasks", sa.Column("credential_refs", sa.String()))
    op.add_column("team_messages", sa.Column("consuming_generation", sa.Integer()))
    op.add_column("team_messages", sa.Column("model_output_id", sa.String()))
    op.add_column("team_messages", sa.Column("model_event_id", sa.Uuid()))


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    op.execute("LOCK TABLE team_sessions, team_tasks, team_messages IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM team_tasks WHERE credential_refs IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError("team credential references must be retained")
    if op.get_bind().scalar(
        sa.text(
            "SELECT 1 FROM team_messages WHERE consuming_generation IS NOT NULL "
            "OR model_event_id IS NOT NULL OR model_output_id IS NOT NULL LIMIT 1"
        )
    ):
        raise RuntimeError("team consumption receipts must be retained")
    for column in ("model_event_id", "model_output_id", "consuming_generation"):
        op.drop_column("team_messages", column)
    op.drop_column("team_tasks", "credential_refs")
