"""Allow an optional end date on a stored API key without changing existing keys."""

import sqlalchemy as sa

from alembic import op

revision = "k01_credential_expiry"
down_revision = "au01_audit_append_only"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("credentials", sa.Column("expires_on", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("credentials", "expires_on")
