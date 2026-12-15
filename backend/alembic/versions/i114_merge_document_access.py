"""Join document history with the session and logout migrations."""

revision = "i114_merge_document_access"
down_revision = ("i109_oidc_logout", "i113_document_cancellations")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
