"""I112: merge the spend breakdown and tool connection wait migration heads.

Revision ID: i112_merge_spend_and_waits
Revises: i111_spend_breakdown, i110_merge_logins_and_waits
Create Date: 2026-12-14
"""

from __future__ import annotations

revision = "i112_merge_spend_and_waits"
down_revision = ("i111_spend_breakdown", "i110_merge_logins_and_waits")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
