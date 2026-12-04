"""Allow an exact Room peer interrupt to consume one server-issued reply."""

import sqlalchemy as sa

from alembic import op
from app.migrations.room_wait_event_source import sqlite_trigger_sql

revision = "i93_room_peer_replies"
down_revision = "i92_room_peer_delegations"
branch_labels = None
depends_on = None


def _kinds(allowed: str) -> None:
    with op.batch_alter_table("room_question_waits") as batch:
        batch.drop_constraint("ck_room_question_waits_kind", type_="check")
        batch.create_check_constraint("ck_room_question_waits_kind", f"kind IN ({allowed})")
    if op.get_bind().dialect.name == "sqlite":
        # Batch table replacement removes these table-local triggers.
        for ddl in sqlite_trigger_sql():
            if "ON room_question_waits" in ddl:
                op.execute(sa.text(ddl))


def upgrade() -> None:
    _kinds("'question','connection','peer_reply'")


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM room_question_waits WHERE kind='peer_reply' LIMIT 1")
    ):
        raise RuntimeError("Retain peer reply receipts before downgrading Rooms.")
    _kinds("'question','connection'")
