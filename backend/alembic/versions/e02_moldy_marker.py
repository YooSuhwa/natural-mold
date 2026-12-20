"""Bind managed profiles to a server-owned marker on their original agent."""

import sqlalchemy as sa

from alembic import op

revision = "e02_moldy_marker"
down_revision = "g01_web_changes"
branch_labels = None
depends_on = None

SCOPE = ["org_id", "tenant_id", "user_id", "is_moldy_managed"]


def upgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    op.add_column(
        "agents",
        sa.Column("is_moldy_managed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "moldy_profiles",
        sa.Column("is_moldy_managed", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.execute("""
        UPDATE agents AS a SET is_moldy_managed = true
        FROM moldy_profiles AS p
        WHERE (a.id, a.org_id, a.tenant_id, a.user_id) =
              (p.agent_id, p.org_id, p.tenant_id, p.user_id)
    """)
    op.create_check_constraint("ck_moldy_profile_marker", "moldy_profiles", "is_moldy_managed")
    op.create_unique_constraint("uq_agents_moldy_owner", "agents", ["id", *SCOPE])
    op.create_foreign_key(
        "fk_moldy_managed_owner",
        "moldy_profiles",
        "agents",
        ["agent_id", *SCOPE],
        ["id", *SCOPE],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("fk_moldy_managed_owner", "moldy_profiles", type_="foreignkey")
    op.drop_constraint("uq_agents_moldy_owner", "agents", type_="unique")
    op.drop_constraint("ck_moldy_profile_marker", "moldy_profiles", type_="check")
    op.drop_column("moldy_profiles", "is_moldy_managed")
    op.drop_column("agents", "is_moldy_managed")
