"""Private, expiring document editing sessions."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i110_document_sessions"
down_revision = "i109_document_copies"
branch_labels = None
depends_on = None

SESSIONS = "document_edit_sessions"


def upgrade() -> None:
    op.create_table(
        SESSIONS,
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "artifact_id",
            sa.Uuid,
            sa.ForeignKey("conversation_artifacts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "version_id",
            sa.Uuid,
            sa.ForeignKey("artifact_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("engine_build", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_document_edit_sessions_artifact_id", SESSIONS, ["artifact_id"])
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, SESSIONS)):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, [SESSIONS]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    op.drop_table(SESSIONS)
