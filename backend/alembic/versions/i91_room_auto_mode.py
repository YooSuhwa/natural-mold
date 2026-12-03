"""Allow explicit opt-in to evaluated automatic Room assignment."""

import sqlalchemy as sa

from alembic import op

revision = "i91_room_auto_mode"
down_revision = "i90_builder_room_return"
branch_labels = None
depends_on = None


def _modes(allowed: str) -> None:
    with op.batch_alter_table("rooms") as batch:
        batch.drop_constraint("ck_rooms_response", type_="check")
        batch.create_check_constraint("ck_rooms_response", f"response_mode IN ({allowed})")


def upgrade() -> None:
    _modes("'mention_only','suggest','automatic'")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM rooms WHERE response_mode='automatic' LIMIT 1")):
        raise RuntimeError("Select a different response mode for automatic Rooms before downgrade.")
    _modes("'mention_only','suggest'")
