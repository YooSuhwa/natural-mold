import sqlalchemy as sa

from alembic import op

revision = "c7119_agent_avatar_source"
down_revision = "e04_moldy_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("image_source", sa.String(16), nullable=True))
    op.add_column("agents", sa.Column("image_appearance_version", sa.Integer(), nullable=True))
    op.add_column("agents", sa.Column("image_capture_version", sa.Integer(), nullable=True))
    op.add_column("agents", sa.Column("previous_image_path", sa.String(500), nullable=True))
    op.execute("UPDATE agents SET image_source = 'generated' WHERE image_path IS NOT NULL")


def downgrade() -> None:
    op.drop_column("agents", "previous_image_path")
    op.drop_column("agents", "image_capture_version")
    op.drop_column("agents", "image_appearance_version")
    op.drop_column("agents", "image_source")
