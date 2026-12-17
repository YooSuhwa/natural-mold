"""D: one anonymous rolling budget shared by all GitHub intake clients."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i121d_github_window"
down_revision = "i120d_intake_lifecycle"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "skill_github_request_window",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("hits", sa.JSON(), nullable=False),
        sa.Column("resume_at", sa.Float(), nullable=False),
    )

    quote = op.get_bind().dialect.identifier_preparer.quote
    name = "skill_github_request_window"
    for sql in (*create_policy_sql(quote, table_policy(quote, name)), *enable_sql(quote, [name])):
        op.execute(sql)


def downgrade():
    op.drop_table("skill_github_request_window")
