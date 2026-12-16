"""I107: merge the tool connection wait and share version migration heads.

Revision ID: i107_merge_waits_and_shares
Revises: i106_tool_connection_waits, i107_share_versions
Create Date: 2026-12-13
"""

from __future__ import annotations

revision = "i107_merge_waits_and_shares"
down_revision = ("i106_tool_connection_waits", "i107_share_versions")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
