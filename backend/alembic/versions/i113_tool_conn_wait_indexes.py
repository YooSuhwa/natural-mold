"""Create the wait lookup indexes an install from the first i106 build is missing.

The first build of ``i106_tool_connection_waits`` had no indexes on ``input_id`` and
``source_run_id``; a later build of the same revision added them, so an install that applied
the first build never got them. This revision creates them when they are missing and leaves
a fresh install as it is. Downgrading keeps them: they belong to i106.

Downgrading past ``i112_merge_spend_and_waits`` needs a named parent, because Alembic
cannot take one relative step down through a merge. See docs/operator-setup.md 14.4.
"""

from alembic import op

revision = "i113_tool_conn_wait_indexes"
down_revision = "i112_merge_spend_and_waits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_tool_conn_wait_input", "tool_connection_waits", ["input_id"], if_not_exists=True
    )
    op.create_index(
        "ix_tool_conn_wait_source_run",
        "tool_connection_waits",
        ["source_run_id"],
        if_not_exists=True,
    )


def downgrade() -> None:
    pass
