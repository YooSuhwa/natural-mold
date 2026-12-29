"""Stop the upgrade while a paid evaluation still needs the path that this version removes."""

import sqlalchemy as sa

from alembic import op

revision = "p01_paid_route_closed"
down_revision = "k01_credential_expiry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    unfinished = op.get_bind().scalar(
        sa.text("""
        SELECT count(*) FROM skill_evaluation_runs
        WHERE status IN ('queued', 'running', 'grading')
          AND run_config->>'v' = '2'
          AND run_config->'quote'->>'send_path' IS DISTINCT FROM 'llm_gateway'
    """)
    )
    if unfinished:
        raise RuntimeError(
            f"{unfinished} paid skill evaluation(s) accepted by the previous version are not "
            "finished. Nothing was changed. Start the previous version again, finish or cancel "
            "them, then retry the upgrade. See docs/operator-setup.md, section 9.1."
        )


def downgrade() -> None:
    pass
