"""Record who started independent work and what its parent is still owed."""

import sqlalchemy as sa

from alembic import op

revision = "i59_async_subagent_tasks"
down_revision = "i58_conversation_inbox_sources"
branch_labels = None
depends_on = None

_TABLE = "independent_chat_jobs"


def upgrade() -> None:
    # Every job stored so far was started by the user from the chat screen.
    op.add_column(_TABLE, sa.Column("origin", sa.String(10), nullable=False, server_default="user"))
    op.add_column(_TABLE, sa.Column("tool_call_id", sa.String(200), nullable=True))
    op.add_column(
        _TABLE,
        sa.Column("notify_parent", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        _TABLE,
        sa.Column("update_strategy", sa.String(10), nullable=False, server_default="enqueue"),
    )
    # The parent conversation is still owed the end of the task's current run.
    op.add_column(
        _TABLE,
        sa.Column("result_owed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(_TABLE, sa.Column("result_delivered_run_id", sa.Uuid(), nullable=True))
    op.add_column(_TABLE, sa.Column("timed_out_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_independent_chat_jobs_origin", _TABLE, sa.column("origin").in_(("user", "agent"))
    )
    op.create_check_constraint(
        "ck_independent_chat_jobs_update_strategy",
        _TABLE,
        sa.column("update_strategy").in_(("enqueue", "interrupt")),
    )
    _keep_work_allowed()
    op.create_index(
        "ix_independent_chat_jobs_result",
        _TABLE,
        ["id"],
        postgresql_where=sa.text("result_owed"),
        sqlite_where=sa.text("result_owed"),
    )


def _keep_work_allowed() -> None:
    """Companies that have independent work today keep it.

    The work and its notices were switched for the whole installation; from here on a
    company's administrator allows them. Where the installation has them on, every
    existing company is recorded as having allowed them, so nothing stops on upgrade.
    New companies start with them off.
    """
    from app.config import settings

    if not (settings.independent_chat_jobs_enabled and settings.chat_work_notifications_enabled):
        return
    tenants = sa.table("tenants", sa.column("id"), sa.column("settings", sa.JSON()))
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text("SET LOCAL app.scope = 'platform'"))
    # Read the latest choices under the same row lock as a company settings update.
    companies = sa.select(tenants.c.id, tenants.c.settings).order_by(tenants.c.id).with_for_update()
    for tenant_id, stored in connection.execute(companies):
        current = dict(stored) if isinstance(stored, dict) else {}
        if current.get("kind") == "personal":
            continue  # on by default
        features = current.get("features")
        features = dict(features) if isinstance(features, dict) else {}
        added = {
            key: True
            for key in ("chat.work_notifications", "agents.async_subagents")
            if key not in features
        }
        if added:
            connection.execute(
                tenants.update()
                .where(tenants.c.id == tenant_id)
                .values(settings={**current, "features": {**features, **added}})
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("SET LOCAL app.scope = 'platform'"))
        bind.execute(sa.text("LOCK TABLE independent_chat_jobs IN ACCESS EXCLUSIVE MODE"))
    if bind.scalar(
        sa.text("""
        SELECT EXISTS (
            SELECT 1 FROM independent_chat_jobs
            WHERE origin <> 'user' OR tool_call_id IS NOT NULL OR notify_parent
               OR update_strategy <> 'enqueue' OR result_owed
               OR result_delivered_run_id IS NOT NULL OR timed_out_at IS NOT NULL
        )
    """)
    ):
        raise RuntimeError("Cannot downgrade while jobs retain agent task or delivery state.")
    op.drop_index("ix_independent_chat_jobs_result", table_name=_TABLE)
    op.drop_constraint("ck_independent_chat_jobs_update_strategy", _TABLE, type_="check")
    op.drop_constraint("ck_independent_chat_jobs_origin", _TABLE, type_="check")
    for name in (
        "timed_out_at",
        "result_delivered_run_id",
        "result_owed",
        "update_strategy",
        "notify_parent",
        "tool_call_id",
        "origin",
    ):
        op.drop_column(_TABLE, name)
