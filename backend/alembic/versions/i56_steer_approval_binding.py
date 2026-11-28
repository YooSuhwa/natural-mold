"""Keep the stopped run and approval batch with each held instruction."""

import sqlalchemy as sa

from alembic import op

revision = "i56_steer_approval_binding"
down_revision = "i55_guardrail_event_action"
branch_labels = None
depends_on = None

_TABLE = "conversation_run_steers"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("approval_run_id", sa.Uuid(), nullable=True))
    op.add_column(_TABLE, sa.Column("approval_interrupt_ids", sa.JSON(), nullable=True))
    op.add_column(_TABLE, sa.Column("refused_text_digest", sa.String(64), nullable=True))
    # Reconstruct only the batch still waiting on its original run. An expired or
    # missing approval cannot justify delivering an older instruction automatically.
    connection = op.get_bind()
    steers = sa.table(
        _TABLE,
        sa.column("id"),
        sa.column("run_id"),
        sa.column("status"),
        sa.column("approval_run_id"),
        sa.column("approval_interrupt_ids", sa.JSON()),
    )
    runs = sa.table(
        "conversation_runs", sa.column("id"), sa.column("interrupt_id"), sa.column("status")
    )
    approvals = sa.table(
        "approval_requests",
        sa.column("run_id"),
        sa.column("kind"),
        sa.column("expires_at", sa.DateTime(timezone=True)),
        sa.column("interrupt_id"),
        sa.column("status"),
    )
    for row_id, run_id, slot, status in connection.execute(
        sa.select(steers.c.id, steers.c.run_id, runs.c.interrupt_id, runs.c.status)
        .join_from(steers, runs, steers.c.run_id == runs.c.id)
        .where(steers.c.status == "held")
    ):
        records = connection.execute(
            sa.select(
                approvals.c.interrupt_id,
                sa.and_(approvals.c.status == "pending", approvals.c.expires_at > sa.func.now()),
            ).where(approvals.c.run_id == run_id, approvals.c.kind == "tool")
        ).all()
        # With no historical batch recorded, a retired sibling makes the original
        # scope ambiguous even if another approval is still open.
        batch = sorted({key for key, _ in records}) if all(live for _, live in records) else []
        if status == "interrupted" and slot and not records:
            batch = [slot]
        update = steers.update().where(steers.c.id == row_id).values(approval_run_id=run_id)
        if batch and (status in {"running", "queued", "interrupted"}):
            update = update.values(approval_interrupt_ids=batch)
        else:
            update = update.values(status="needs_review")
        connection.execute(update)


def downgrade() -> None:
    op.drop_column(_TABLE, "refused_text_digest")
    op.drop_column(_TABLE, "approval_interrupt_ids")
    op.drop_column(_TABLE, "approval_run_id")
