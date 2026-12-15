"""Keep one verified publication receipt per logical document output."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i108_document_generation"
down_revision = "i107_share_versions"
branch_labels = None
depends_on = None
TABLE = "document_generation_outputs"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column(
            "artifact_id",
            sa.Uuid,
            sa.ForeignKey("conversation_artifacts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "version_id",
            sa.Uuid,
            sa.ForeignKey("artifact_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("output_id", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("checked_sha256", sa.String(64), nullable=False),
        sa.Column("generator_build", sa.String(80), nullable=False),
        sa.Column("spec_revision", sa.Integer, nullable=False),
        sa.Column("validation", sa.JSON, nullable=False),
        sa.UniqueConstraint("run_id", "output_id", name="uq_document_generation_run_output"),
    )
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
