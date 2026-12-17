"""Pin A tool versions at chat admission."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "a_db34_tool_plans"
down_revision = "i118_execution_contract"
branch_labels = None
depends_on = None


def upgrade():
    name = "tool_request_plans"
    op.create_table(
        name,
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("scope_kind", sa.String(), nullable=False),
        sa.Column("basic_version", sa.Integer(), nullable=False),
        sa.Column("search_version", sa.Integer(), nullable=False),
        sa.CheckConstraint("scope_kind='org'"),
        sa.ForeignKeyConstraint(
            ["org_id", "tenant_id"], ["organizations.id", "organizations.tenant_id"]
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "scope_kind", "org_id", "request_id"],
            [
                "execution_requests.tenant_id",
                "execution_requests.scope_kind",
                "execution_requests.scope_id",
                "execution_requests.request_id",
            ],
            ondelete="CASCADE",
        ),
    )
    if op.get_bind().dialect.name == "postgresql":
        quote = op.get_bind().dialect.identifier_preparer.quote
        for sql in (
            *create_policy_sql(quote, table_policy(quote, name)),
            *enable_sql(quote, (name,)),
        ):
            op.execute(sql)


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL app.scope = 'platform'")
        op.execute("LOCK TABLE tool_request_plans IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT 1 FROM tool_request_plans LIMIT 1")):
        raise RuntimeError("tool plan references remain")
    op.drop_table("tool_request_plans")
