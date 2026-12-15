"""Record private conversion cancellations before registering an output."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i113_document_cancellations"
down_revision = "i112_document_images"
branch_labels = None
depends_on = None

TABLE = "document_conversion_cancellations"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column(
            "target_id",
            sa.Uuid,
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("request_id", sa.Uuid, primary_key=True),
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
