"""Let an instruction wait with a run that stopped for an approval."""

from alembic import op

revision = "i54_held_run_steers"
down_revision = "i53_user_preferences"
branch_labels = None
depends_on = None

_TABLE = "conversation_run_steers"
_NAME = "ck_run_steers_status"


def upgrade() -> None:
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_constraint(_NAME, type_="check")
        batch.create_check_constraint(
            _NAME, "status IN ('pending', 'held', 'applied', 'queued', 'needs_review')"
        )


def downgrade() -> None:
    # A held instruction was never given to a model: leave it for the user to review.
    op.execute(f"UPDATE {_TABLE} SET status = 'needs_review' WHERE status = 'held'")  # noqa: S608
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_constraint(_NAME, type_="check")
        batch.create_check_constraint(
            _NAME, "status IN ('pending', 'applied', 'queued', 'needs_review')"
        )
