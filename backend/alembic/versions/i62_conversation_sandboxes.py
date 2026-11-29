"""Scope persistent sandboxes to the conversation; the goal becomes optional (D2).

A workspace used to belong to one goal version, so editing the goal started a new one.
It now belongs to the conversation: ``goal_id`` and ``goal_version`` stay as optional
attributes, both set or both empty. A workspace that waits for a person (``unresolved``)
or for its deletion (``retiring``, ``deleting``) no longer holds the conversation's only
live slot, because a conversation-scoped fingerprint would otherwise stay blocked by it.
"""

import sqlalchemy as sa

from alembic import op

revision = "i62_conversation_sandboxes"
down_revision = "i61_steer_attachments"
branch_labels = None
depends_on = None

_TABLE = "goal_sandboxes"
_CHECK = "ck_goal_sandboxes_versions"
_LIVE = "uq_goal_sandboxes_live_scope"


def _live_index(where: str) -> None:
    op.create_index(
        _LIVE,
        _TABLE,
        ["scope_hash"],
        unique=True,
        postgresql_where=sa.text(where),
        sqlite_where=sa.text(where),
    )


def upgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column("goal_id", existing_type=sa.Uuid(), nullable=True)
        batch.alter_column("goal_version", existing_type=sa.Integer(), nullable=True)
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        "(goal_version IS NULL OR goal_version > 0) AND policy_version > 0 "
        "AND ((goal_id IS NULL) = (goal_version IS NULL))",
    )
    op.drop_index(_LIVE, table_name=_TABLE)
    _live_index("state NOT IN ('deleted', 'unresolved', 'retiring', 'deleting')")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL app.scope = 'platform'"))
    goalless = bind.scalar(
        sa.text(f"SELECT EXISTS (SELECT 1 FROM {_TABLE} WHERE goal_id IS NULL)")  # noqa: S608
    )
    if goalless:
        raise RuntimeError("Cannot downgrade while conversation workspaces have no goal.")
    shadowed = bind.scalar(
        sa.text(
            f"SELECT EXISTS (SELECT 1 FROM {_TABLE} WHERE state <> 'deleted' "  # noqa: S608
            "GROUP BY scope_hash HAVING COUNT(*) > 1)"
        )
    )
    if shadowed:
        raise RuntimeError("Cannot downgrade while a released workspace shares a live scope.")
    op.drop_index(_LIVE, table_name=_TABLE)
    _live_index("state <> 'deleted'")
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column("goal_version", existing_type=sa.Integer(), nullable=False)
        batch.alter_column("goal_id", existing_type=sa.Uuid(), nullable=False)
    op.create_check_constraint(_CHECK, _TABLE, "goal_version > 0 AND policy_version > 0")
