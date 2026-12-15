"""I116: merge the document spend and tool connection wait index migration heads.

Revision ID: i116_merge_docs_wait_indexes
Revises: i115_document_spend_merge, i113_tool_conn_wait_indexes
Create Date: 2026-12-16
"""

from __future__ import annotations

revision = "i116_merge_docs_wait_indexes"
down_revision = ("i115_document_spend_merge", "i113_tool_conn_wait_indexes")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
