"""Record who put an input into a conversation, and deliver each one once."""

import sqlalchemy as sa

from alembic import op

revision = "i58_conversation_inbox_sources"
down_revision = "i57_guardrail_warning_history"
branch_labels = None
depends_on = None

_INPUTS = "conversation_run_inputs"
_STEERS = "conversation_run_steers"
_SOURCES = (
    "user_steer",
    "subagent_result",
    "parent_instruction",
    "conversation_message",
    "conversation_reply",
)


def _sender_columns(table: str) -> None:
    for name in ("sender_conversation_id", "sender_run_id", "sender_task_id"):
        op.add_column(table, sa.Column(name, sa.Uuid(), nullable=True))
    op.add_column(table, sa.Column("delivery_key", sa.String(200), nullable=True))


def upgrade() -> None:
    _sender_columns(_INPUTS)
    op.create_index(
        "uq_conversation_run_inputs_delivery",
        _INPUTS,
        ["conversation_id", "source", "delivery_key"],
        unique=True,
        postgresql_where=sa.text("delivery_key IS NOT NULL"),
        sqlite_where=sa.text("delivery_key IS NOT NULL"),
    )
    # Every instruction stored so far was typed by the conversation's user.
    op.add_column(
        _STEERS,
        sa.Column("source", sa.String(30), nullable=False, server_default="user_steer"),
    )
    _sender_columns(_STEERS)
    op.create_check_constraint("ck_run_steers_source", _STEERS, sa.column("source").in_(_SOURCES))
    op.create_index(
        "uq_run_steers_delivery",
        _STEERS,
        ["conversation_id", "source", "delivery_key"],
        unique=True,
        postgresql_where=sa.text("delivery_key IS NOT NULL"),
        sqlite_where=sa.text("delivery_key IS NOT NULL"),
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
    # Inputs bound to a newly started child also carry provenance even when source is chat.
    if bind.scalar(
        sa.text("""
        SELECT EXISTS (
            SELECT 1 FROM conversation_run_inputs
            WHERE source IN ('subagent_result', 'parent_instruction', 'conversation_message',
                             'conversation_reply')
               OR sender_conversation_id IS NOT NULL OR sender_run_id IS NOT NULL
               OR sender_task_id IS NOT NULL OR delivery_key IS NOT NULL
        ) OR EXISTS (
            SELECT 1 FROM conversation_run_steers
            WHERE source <> 'user_steer'
               OR sender_conversation_id IS NOT NULL OR sender_run_id IS NOT NULL
               OR sender_task_id IS NOT NULL OR delivery_key IS NOT NULL
        )
    """)
    ):
        raise RuntimeError("Cannot downgrade while the inbox retains inputs from agents.")
    op.drop_index("uq_run_steers_delivery", table_name=_STEERS)
    op.drop_constraint("ck_run_steers_source", _STEERS, type_="check")
    op.drop_index("uq_conversation_run_inputs_delivery", table_name=_INPUTS)
    for table in (_STEERS, _INPUTS):
        op.drop_column(table, "delivery_key")
        for name in ("sender_task_id", "sender_run_id", "sender_conversation_id"):
            op.drop_column(table, name)
    op.drop_column(_STEERS, "source")
