"""Track the one reply owed for a request another conversation sent."""

import sqlalchemy as sa

from alembic import op

revision = "i60_conversation_message_replies"
down_revision = "i59_async_subagent_tasks"
branch_labels = None
depends_on = None

_TABLES = (
    ("conversation_run_inputs", "ix_conversation_run_inputs_reply"),
    ("conversation_run_steers", "ix_run_steers_reply"),
)
# What a run has sent is counted against its limit before each request.
_SENT = (
    ("conversation_run_inputs", "ix_conversation_run_inputs_sender_run"),
    ("conversation_run_steers", "ix_run_steers_sender_run"),
)


def upgrade() -> None:
    for table, index in _TABLES:
        # NULL: no reply is expected. ``expected`` until the run that handled the request
        # ends, then ``sent``.
        op.add_column(table, sa.Column("reply_state", sa.String(10), nullable=True))
        op.create_check_constraint(
            f"ck_{table}_reply_state",
            table,
            sa.or_(
                sa.column("reply_state").is_(None),
                sa.column("reply_state").in_(("expected", "sent")),
            ),
        )
        op.create_index(
            index,
            table,
            ["conversation_id"],
            postgresql_where=sa.text("reply_state = 'expected'"),
            sqlite_where=sa.text("reply_state = 'expected'"),
        )

    for table, index in _SENT:
        op.create_index(
            index,
            table,
            ["sender_run_id"],
            postgresql_where=sa.text("sender_run_id IS NOT NULL"),
            sqlite_where=sa.text("sender_run_id IS NOT NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL app.scope = 'platform'"))
        bind.execute(
            sa.text(
                "LOCK TABLE conversation_run_inputs, conversation_run_steers "
                "IN ACCESS EXCLUSIVE MODE"
            )
        )
    if bind.scalar(
        sa.text("""
        SELECT EXISTS (SELECT 1 FROM conversation_run_inputs WHERE reply_state IS NOT NULL)
            OR EXISTS (SELECT 1 FROM conversation_run_steers WHERE reply_state IS NOT NULL)
    """)
    ):
        raise RuntimeError("Cannot downgrade while the inbox retains expected or sent replies.")
    for table, index in _SENT:
        op.drop_index(index, table_name=table)
    for table, index in _TABLES:
        op.drop_index(index, table_name=table)
        op.drop_constraint(f"ck_{table}_reply_state", table, type_="check")
        op.drop_column(table, "reply_state")
