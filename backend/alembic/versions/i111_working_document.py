"""User-controlled, branch-local document references."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i111_working_document"
down_revision = "i110_document_sessions"
branch_labels = None
depends_on = None

TABLE = "working_documents"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column(
            "conversation_id",
            sa.Uuid,
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("branch", sa.String(64), primary_key=True),
        sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("policy", sa.String(10), nullable=False),
        sa.Column(
            "artifact_id", sa.Uuid, sa.ForeignKey("conversation_artifacts.id", ondelete="SET NULL")
        ),
        sa.Column(
            "version_id", sa.Uuid, sa.ForeignKey("artifact_versions.id", ondelete="SET NULL")
        ),
        sa.Column("target_id", sa.Uuid),
        sa.Column("selection_start", sa.Integer),
        sa.Column("selection_end", sa.Integer),
    )
    op.create_index("ix_working_documents_artifact_id", TABLE, ["artifact_id"])
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, TABLE)):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, [TABLE]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    op.drop_table(TABLE)
