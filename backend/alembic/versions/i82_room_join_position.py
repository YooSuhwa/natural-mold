"""Record the journal position at effective membership confirmation."""

import sqlalchemy as sa

from alembic import op

revision = "i82_room_join_position"
down_revision = "i81_room_progress"
branch_labels = None
depends_on = None

_TABLE = "room_member_periods"
_HISTORICAL = """COALESCE((
        SELECT MAX(e.seq) FROM room_events AS e
        WHERE e.room_id = p.room_id AND e.org_id = p.org_id AND e.tenant_id = p.tenant_id
          AND e.created_at <= p.joined_at
    ), 0)"""


def upgrade() -> None:
    db = op.get_bind()
    pg = db.dialect.name == "postgresql"
    if pg:
        op.execute("SET LOCAL row_security = off")
    op.add_column(
        _TABLE, sa.Column("joined_seq", sa.BigInteger(), nullable=False, server_default="0")
    )
    op.execute(f"UPDATE room_member_periods AS p SET joined_seq = {_HISTORICAL}")
    if pg:
        # Old application versions can still confirm a new period during a rolling deploy.
        schema = db.dialect.identifier_preparer.quote_identifier(
            str(db.scalar(sa.text("SELECT current_schema()")))
        )
        op.execute(f"""
            CREATE FUNCTION moldy_room_join_position() RETURNS trigger LANGUAGE plpgsql
            SECURITY INVOKER SET search_path=pg_catalog, {schema}, pg_temp AS $fn$
            BEGIN
                SELECT journal_seq INTO STRICT NEW.joined_seq FROM rooms
                WHERE id=NEW.room_id AND tenant_id=NEW.tenant_id AND org_id=NEW.org_id
                FOR UPDATE;
                RETURN NEW;
            END $fn$
        """)
        op.execute(
            "CREATE TRIGGER room_join_position BEFORE INSERT ON room_member_periods "
            "FOR EACH ROW EXECUTE FUNCTION moldy_room_join_position()"
        )


def downgrade() -> None:
    db = op.get_bind()
    pg = db.dialect.name == "postgresql"
    if pg:
        op.execute("SET LOCAL row_security = off")
        op.execute("LOCK TABLE rooms, room_member_periods, room_events IN ACCESS EXCLUSIVE MODE")
    if db.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM room_member_periods AS p "
            f"WHERE p.joined_seq <> {_HISTORICAL})"
        )
    ):
        raise RuntimeError("Retain the recorded Room membership positions before downgrading i82")
    if pg:
        op.execute("DROP TRIGGER room_join_position ON room_member_periods")
        op.execute("DROP FUNCTION moldy_room_join_position()")
    op.drop_column(_TABLE, "joined_seq")
