"""Keep which question a recall and a goal text were first sent with.

Later turns put both back in front of that question. Rows written before stay empty and are
not brought back.
"""

import sqlalchemy as sa

from alembic import op

revision = "q01_context_questions"
down_revision = "co01_conversation_activity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "memory_recall_runs", sa.Column("question_message_id", sa.String(255), nullable=True)
    )
    op.add_column("goal_attempts", sa.Column("question_message_id", sa.String(255), nullable=True))
    op.add_column("goal_attempts", sa.Column("goal_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("goal_attempts", "goal_text")
    op.drop_column("goal_attempts", "question_message_id")
    op.drop_column("memory_recall_runs", "question_message_id")
