"""Let an instruction for the working run carry attachments and references."""

import sqlalchemy as sa

from alembic import op

revision = "i61_steer_attachments"
down_revision = "i60_conversation_message_replies"
branch_labels = None
depends_on = None

_TABLE = "conversation_run_steers"


def upgrade() -> None:
    # Uploads of this conversation the instruction refers to, in the order sent.
    op.add_column(
        _TABLE,
        sa.Column("attachment_ids", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
    )
    # The image destination allowed when the instruction was accepted (as on queued inputs).
    op.add_column(_TABLE, sa.Column("image_description_admission", sa.JSON(), nullable=True))
    # The referenced resources as the server froze them when it accepted the instruction.
    op.add_column(_TABLE, sa.Column("resource_context", sa.JSON(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL app.scope = 'platform'"))
    kept = bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM conversation_run_steers "
            "WHERE resource_context IS NOT NULL OR image_description_admission IS NOT NULL "
            "OR CAST(attachment_ids AS TEXT) NOT IN ('[]', '[ ]'))"
        )
    )
    if kept:
        raise RuntimeError("Cannot downgrade while instructions carry attachments or references.")
    for name in ("resource_context", "image_description_admission", "attachment_ids"):
        op.drop_column(_TABLE, name)
