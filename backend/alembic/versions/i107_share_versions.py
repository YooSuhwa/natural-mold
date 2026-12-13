"""Pin the exact versions visible at publication."""

import sqlalchemy as sa

from alembic import op

revision = "i107_share_versions"
down_revision = "i106_document_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("share_links", sa.Column("artifact_versions", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("share_links", "artifact_versions")
