"""Allow each organization membership to set its own weekly spend limit."""

import sqlalchemy as sa

from alembic import op
from app.migrations.sqlite_batch import preserve_sqlite_triggers

revision = "i99_member_weekly_limit"
down_revision = "i98_room_automations"
branch_labels = None
depends_on = None

_TABLE = "organization_members"
_CHECK = "ck_organization_members_weekly_spend_limit"


def upgrade() -> None:
    with preserve_sqlite_triggers(op.get_bind()), op.batch_alter_table(_TABLE) as batch:
        batch.add_column(sa.Column("weekly_spend_limit", sa.Numeric(20, 8), nullable=True))
        batch.create_check_constraint(_CHECK, "weekly_spend_limit >= 0")


def downgrade() -> None:
    with preserve_sqlite_triggers(op.get_bind()), op.batch_alter_table(_TABLE) as batch:
        batch.drop_constraint(_CHECK, type_="check")
        batch.drop_column("weekly_spend_limit")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""UPDATE organizations
                      SET settings = settings::jsonb - 'default_member_weekly_limit'
                      WHERE settings::jsonb ? 'default_member_weekly_limit'""")
    else:
        op.execute("""UPDATE organizations
                      SET settings = json_remove(settings, '$.default_member_weekly_limit')
                      WHERE json_type(settings, '$.default_member_weekly_limit') IS NOT NULL""")
