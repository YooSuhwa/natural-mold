"""Keep a run's connection pins across another run's OAuth token refresh (3-5).

A token refresh and the ``auth_needed`` mark of a refused token leave
``credentials.updated_at`` as it was, so ``updated_at`` (``Credential.connection_revision``)
is a connection's revision for this release and the previous one alike: a pin written by
either release matches on every row, and every other write (a reconnect, a key rotation,
the previous release's own refresh) moves it. ``connection_kept_at`` records when a refresh
or a mark last wrote the row, so a stale token's 401 does not mark a credential refreshed
after the run read it. NULL (every existing row) means no write kept the revision yet.
Downgrading drops the column; ``updated_at`` stays the revision.
"""

import sqlalchemy as sa

from alembic import op

revision = "i108_credential_connection_rev"
down_revision = "i107_tool_receipt_auth_rejected"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.add_column(sa.Column("connection_kept_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.drop_column("connection_kept_at")
