"""Old reservations have no proof of non-delivery. Only a new claim may send."""

import sqlalchemy as sa

from alembic import op

revision = "b120_image_transport"
down_revision = "b119_skill_plans"
branch_labels = None
depends_on = None
TABLE = "skill_cost_reservations"


def upgrade() -> None:
    op.add_column(
        TABLE,
        sa.Column("transport_started", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column(TABLE, sa.Column("image_sha256", sa.String(), nullable=True))
    op.create_check_constraint("ck_skill_image_sha256", TABLE, "image_sha256 ~ '^[0-9a-f]{64}$'")


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    op.execute("LOCK TABLE skill_cost_reservations IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.select(sa.literal(1)).select_from(sa.table(TABLE)).limit(1)):
        raise RuntimeError("image transport evidence must be retained")
    op.drop_constraint("ck_skill_image_sha256", TABLE, type_="check")
    op.drop_column(TABLE, "image_sha256")
    op.drop_column(TABLE, "transport_started")
