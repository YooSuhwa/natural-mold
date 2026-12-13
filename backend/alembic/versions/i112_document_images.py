"""Retain uploads while a private document version uses them."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i112_document_images"
down_revision = "i111_working_document"
branch_labels = None
depends_on = None

TABLE = "document_image_links"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column(
            "version_id",
            sa.Uuid,
            sa.ForeignKey("artifact_versions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "attachment_id",
            sa.Uuid,
            sa.ForeignKey("message_attachments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_index("ix_document_image_links_attachment_id", TABLE, ["attachment_id"])
    bind = op.get_bind()
    # Pre-release copies may already carry resource metadata. Preserve only live,
    # same-owner references. Older product versions had no such metadata.
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text("""
        INSERT INTO document_image_links (version_id, attachment_id)
        SELECT DISTINCT v.id, m.id FROM artifact_versions v
        JOIN conversation_artifacts a ON a.id=v.artifact_id
        CROSS JOIN LATERAL json_array_elements(
            CASE WHEN json_typeof(v.metadata_json::json->'resources')='array'
            THEN v.metadata_json::json->'resources' ELSE '[]'::json END
        ) AS r
        JOIN message_attachments m ON m.id::text=r->>'attachment_id'
        WHERE m.user_id=a.user_id AND m.org_id=a.org_id AND m.tenant_id=a.tenant_id
        """)
        )
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, TABLE)):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, [TABLE]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    op.drop_table(TABLE)
