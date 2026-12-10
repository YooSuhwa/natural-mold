"""Record only the source and protection evidence for requester-visible Room progress."""

import logging

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import TablePolicy, create_policy_sql, enable_sql

revision = "i81_room_progress"
down_revision = "i80_room_table_grants"
branch_labels = None
depends_on = None

_TABLE = "room_progress_sources"
_CURRENT = (
    "SELECT 1 FROM conversation_runs r WHERE r.id=NEW.run_id "
    "AND r.conversation_id=NEW.conversation_id AND r.owner_generation=NEW.owner_generation "
    "AND r.is_active AND r.status='running' AND r.cancel_requested_at IS NULL"
)


def _protect() -> None:
    db = op.get_bind()
    if db.dialect.name == "sqlite":
        op.execute(
            f"CREATE TRIGGER ck_room_progress_fence BEFORE INSERT ON {_TABLE} "
            f"FOR EACH ROW WHEN NOT EXISTS ({_CURRENT}) "
            "BEGIN SELECT RAISE(ABORT, 'Stale Room progress generation'); END"
        )
        op.execute(
            f"CREATE TRIGGER ck_room_progress_immutable BEFORE UPDATE ON {_TABLE} "
            "FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'Room progress is immutable'); END"
        )
        return
    if db.dialect.name != "postgresql":
        return
    quote = db.dialect.identifier_preparer.quote_identifier
    schema = quote(str(db.scalar(sa.text("SELECT current_schema()"))))
    op.execute(f"""
        CREATE FUNCTION moldy_check_room_progress_fence() RETURNS trigger LANGUAGE plpgsql
        SECURITY INVOKER SET search_path=pg_catalog, {schema}, pg_temp AS $fn$
        BEGIN
            IF NOT EXISTS ({_CURRENT}) THEN
                RAISE EXCEPTION USING ERRCODE='23514', CONSTRAINT=TG_NAME,
                    MESSAGE='Stale Room progress generation';
            END IF;
            RETURN NEW;
        END $fn$
    """)
    op.execute(
        f"CREATE TRIGGER ck_room_progress_fence AFTER INSERT ON {_TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION moldy_check_room_progress_fence()"
    )
    op.execute(
        f"CREATE TRIGGER ck_room_progress_immutable BEFORE UPDATE ON {_TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION moldy_immutable_room_execution()"
    )
    tenant = "nullif(current_setting('app.tenant_id', true), '')::uuid"
    match = f"(current_setting('app.scope', true) = 'platform') OR tenant_id = {tenant}"
    for statement in create_policy_sql(quote, TablePolicy(_TABLE, match, match)):
        db.exec_driver_sql(statement)
    if settings.db_rls_enabled:
        for statement in enable_sql(quote, (_TABLE,)):
            db.exec_driver_sql(statement)
    role = app_role(db)
    grantees = f"PUBLIC, {quote(role)}" if role else "PUBLIC"
    table = f"{schema}.{quote(_TABLE)}"
    db.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM {grantees}")
    if role:
        db.exec_driver_sql(f"GRANT SELECT, INSERT, DELETE ON TABLE {table} TO {quote(role)}")
        if db.scalar(
            sa.text("SELECT has_table_privilege(:role, :name, 'TRUNCATE')"),
            {"role": role, "name": table},
        ):
            raise RuntimeError("Room progress role inherits TRUNCATE, which bypasses RLS")
        if db.scalar(
            sa.text("""
            SELECT has_table_privilege(:role, :name, 'UPDATE, TRIGGER, REFERENCES,
                    INSERT WITH GRANT OPTION, SELECT WITH GRANT OPTION, DELETE WITH GRANT OPTION')
                OR has_any_column_privilege(:role, :name, 'UPDATE, REFERENCES,
                    INSERT WITH GRANT OPTION, SELECT WITH GRANT OPTION')
        """),
            {"role": role, "name": table},
        ):
            logging.getLogger("alembic.runtime.migration").warning(
                "Role %s retains additional inherited privileges on %s", role, _TABLE
            )


def upgrade() -> None:
    op.create_index(
        "uq_room_progress_request_period", "room_requests", ["id", "member_period_id"], unique=True
    )
    op.create_table(
        "room_progress_sources",
        sa.Column("progress_id", sa.Uuid(), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("member_period_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("trace_message_key", sa.String(length=64), nullable=False),
        sa.Column("owner_generation", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("frame", sa.Integer(), nullable=False),
        sa.Column("object_version", sa.Integer(), nullable=False),
        sa.Column(
            "previous_version",
            sa.Integer(),
            sa.Computed("CASE WHEN object_version > 1 THEN object_version - 1 END", persisted=True),
            nullable=True,
        ),
        sa.Column("source_policy_version", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("policy_semantic_digest", sa.String(length=64), nullable=False),
        sa.Column("detector_version", sa.String(length=128), nullable=False),
        sa.Column("digest_version", sa.String(length=80), nullable=False),
        sa.Column("prefix_digest", sa.String(length=64), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(prefix_digest) = 64 AND length(digest_version) > 15 "
            "AND digest_version LIKE 'tenant-hmac-v1:%'",
            name="ck_room_progress_digest",
        ),
        sa.CheckConstraint(
            "replace(trace_message_key, '-', '') = replace(CAST(run_id AS VARCHAR(36)), '-', '')",
            name="ck_room_progress_trace_run",
        ),
        sa.CheckConstraint(
            "length(source_policy_version) > 0 AND length(policy_version) > 0 AND "
            "length(policy_semantic_digest) = 64 AND length(detector_version) > 0",
            name="ck_room_progress_policy",
        ),
        sa.CheckConstraint(
            "ordinal > 0 AND frame >= 0 AND object_version > 0 AND owner_generation >= 0",
            name="ck_room_progress_position",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id"],
            ["room_assignments.id", "room_assignments.room_id", "room_assignments.request_id"],
            name="fk_room_progress_assignment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_progress_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["progress_id", "run_id", "owner_generation", "previous_version"],
            [
                "room_progress_sources.progress_id",
                "room_progress_sources.run_id",
                "room_progress_sources.owner_generation",
                "room_progress_sources.object_version",
            ],
            name="fk_room_progress_predecessor",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "member_period_id"],
            ["room_requests.id", "room_requests.member_period_id"],
            name="fk_room_progress_period",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_progress_sources_room_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["trace_id", "conversation_id", "trace_message_key"],
            [
                "message_events.id",
                "message_events.conversation_id",
                "message_events.assistant_msg_id",
            ],
            name="fk_room_progress_trace",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("progress_id", "object_version", name="uq_room_progress_object"),
        sa.UniqueConstraint(
            "progress_id",
            "run_id",
            "owner_generation",
            "object_version",
            name="uq_room_progress_predecessor",
        ),
        sa.UniqueConstraint(
            "run_id", "owner_generation", "object_version", name="uq_room_progress_version"
        ),
        sa.UniqueConstraint(
            "run_id", "owner_generation", "ordinal", "frame", name="uq_room_progress_frame"
        ),
    )
    _protect()


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        op.execute("SET LOCAL row_security = off")
        op.execute("LOCK TABLE room_progress_sources IN ACCESS EXCLUSIVE MODE")
    if db.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM room_progress_sources)")):
        raise RuntimeError("Retain admitted Room progress before downgrading i81_room_progress")
    op.drop_table(_TABLE)
    if db.dialect.name == "postgresql":
        op.execute("DROP FUNCTION moldy_check_room_progress_fence()")
    op.drop_index("uq_room_progress_request_period", table_name="room_requests")
