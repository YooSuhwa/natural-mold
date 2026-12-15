"""Bind an immutable attachment to its private working copies and idempotent requests."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i109_document_copies"
down_revision = "i108_document_generation"
branch_labels = None
depends_on = None

COPIES = "document_working_copies"
REQUESTS = "document_copy_requests"


def upgrade() -> None:
    op.create_table(
        COPIES,
        sa.Column(
            "artifact_id",
            sa.Uuid,
            sa.ForeignKey("conversation_artifacts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "source_attachment_id",
            sa.Uuid,
            sa.ForeignKey("message_attachments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "ix_document_working_copies_source_attachment_id", COPIES, ["source_attachment_id"]
    )
    op.create_table(
        REQUESTS,
        sa.Column(
            "target_id",
            sa.Uuid,
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("request_id", sa.Uuid, primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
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
    )
    op.create_index("ix_document_copy_requests_artifact_id", REQUESTS, ["artifact_id"])
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for table in (COPIES, REQUESTS):
            for statement in create_policy_sql(quote, table_policy(quote, table)):
                op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, [COPIES, REQUESTS]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    op.drop_table(REQUESTS)
    op.drop_table(COPIES)
