"""Stage private document changes until the owner confirms the exact digest."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i106_document_proposals"
down_revision = "i105_email_verify_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_proposals",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "artifact_id",
            sa.Uuid,
            sa.ForeignKey("conversation_artifacts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_id",
            sa.Uuid,
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("base_version_id", sa.Uuid, nullable=False),
        sa.Column("request_id", sa.Uuid, nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("validation", sa.JSON, nullable=True),
        sa.Column("preview", sa.LargeBinary, nullable=True),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("result", sa.JSON, nullable=True),
        sa.UniqueConstraint("target_id", "request_id", name="uq_artifact_proposal_request"),
    )
    op.create_index("ix_artifact_proposal_parent", "artifact_proposals", ["artifact_id"])

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, "artifact_proposals")):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, ["artifact_proposals"]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    op.drop_table("artifact_proposals")
