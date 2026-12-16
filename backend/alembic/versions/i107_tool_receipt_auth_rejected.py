"""Record a recovery-fenced write the provider refused for authentication (3-7).

The receipt keeps the public auth error result the model received in ``result_json``,
so a later recovery generation replays it instead of calling the tool again. Once such
rows exist this revision is not downgraded: the old constraint would reject them.
"""

import sqlalchemy as sa

from alembic import op

revision = "i107_tool_receipt_auth_rejected"
down_revision = "i107_merge_waits_and_shares"
branch_labels = None
depends_on = None

_TABLE = "conversation_run_tool_receipts"
_CHECK = "ck_run_tool_receipt_status"


def _statuses(allowed: str) -> None:
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_constraint(_CHECK, type_="check")
        batch.create_check_constraint(_CHECK, f"status IN ({allowed})")


def upgrade() -> None:
    _statuses("'started','completed','auth_rejected'")


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("SET LOCAL row_security = off")
        db.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE")
    if db.scalar(sa.text(f"SELECT 1 FROM {_TABLE} WHERE status = 'auth_rejected' LIMIT 1")):
        raise RuntimeError(
            "Tool receipts recorded as auth_rejected exist; "
            "i107_tool_receipt_auth_rejected cannot be downgraded once such rows exist."
        )
    _statuses("'started','completed'")
