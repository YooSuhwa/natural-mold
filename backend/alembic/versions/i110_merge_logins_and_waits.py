"""I110: merge the login session and tool connection wait migration heads.

Revision ID: i110_merge_logins_and_waits
Revises: i109_oidc_logout, i108_credential_connection_rev
Create Date: 2026-12-14
"""

from __future__ import annotations

revision = "i110_merge_logins_and_waits"
down_revision = ("i109_oidc_logout", "i108_credential_connection_rev")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
