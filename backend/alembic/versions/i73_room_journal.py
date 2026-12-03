"""Keep admitted room revisions, replay receipts and room-ordered event references."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import TablePolicy, create_policy_sql, enable_sql

revision = "i73_room_journal"
down_revision = "i72_room_work"
branch_labels = None
depends_on = None

_TABLES = ("room_command_receipts", "room_message_versions", "room_events")
_DEFERRED = {"deferrable": True, "initially": "DEFERRED"}


def _create_journal() -> None:
    op.create_table(
        "room_command_receipts",
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("member_period_id", sa.Uuid(), nullable=True),
        sa.Column("command_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=40), nullable=False),
        sa.Column("result", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("digest_version", sa.String(length=80), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "length(request_digest) = 64 AND digest_version LIKE 'tenant-hmac-v1:%' "
            "AND length(digest_version) > 15",
            name="ck_room_command_digest",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_command_receipts_room_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "room_id", "actor_user_id", "command_id", name="uq_room_command_receipt_key"
        ),
        sa.UniqueConstraint("room_id", "id", name="uq_room_command_receipt_scope"),
    )
    op.create_table(
        "room_message_versions",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("receipt_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("moderation_reason", sa.String(length=24), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("body_digest", sa.String(length=64), nullable=True),
        sa.Column("policy_version", sa.String(length=64), nullable=True),
        sa.Column("policy_semantic_digest", sa.String(length=64), nullable=True),
        sa.Column("detector_version", sa.String(length=128), nullable=True),
        sa.Column("mentioned_user_ids", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("target_agent_ids", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "(state IN ('posted','edited') AND body IS NOT NULL) OR "
            "(state IN ('deleted','hidden') AND body IS NULL)",
            name="ck_room_version_body",
        ),
        sa.CheckConstraint(
            "moderation_reason IS NULL OR (state = 'hidden' AND "
            "moderation_reason IN ('personal_data','inappropriate','other'))",
            name="ck_room_version_moderation",
        ),
        sa.CheckConstraint(
            "receipt_id IS NOT NULL OR (state = 'posted' AND version = 1)",
            name="ck_room_version_receipt",
        ),
        sa.CheckConstraint("state != 'posted' OR version = 1", name="ck_room_version_first"),
        sa.CheckConstraint("version >= 1", name="ck_room_version_number"),
        sa.ForeignKeyConstraint(
            ["message_id", "room_id"],
            ["room_messages.id", "room_messages.room_id"],
            name="fk_room_version_message",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_message_versions_room_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_version_receipt",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("receipt_id", name="uq_room_version_receipt"),
        sa.UniqueConstraint("room_id", "message_id", "version", name="uq_room_version_message"),
    )
    op.create_table(
        "room_events",
        sa.Column("object_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=True),
        sa.Column("wait_reason", sa.String(length=40), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=True),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("origin_kind", sa.String(length=40), nullable=False),
        sa.Column("origin_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("frame", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=48), nullable=False),
        sa.Column("audience", sa.String(length=16), nullable=False),
        sa.Column("recipient_user_id", sa.Uuid(), nullable=True),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("message_version", sa.Integer(), nullable=True),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("assignment_id", sa.Uuid(), nullable=True),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "(audience = 'room' AND recipient_user_id IS NULL) OR "
            "(audience = 'requester' AND recipient_user_id IS NOT NULL)",
            name="ck_room_event_audience",
        ),
        sa.CheckConstraint(
            "wait_reason IS NULL OR audience = 'requester'", name="ck_room_event_private_reason"
        ),
        sa.CheckConstraint(
            "(message_id IS NULL) = (message_version IS NULL)", name="ck_room_event_version"
        ),
        sa.CheckConstraint(
            "assignment_id IS NULL OR request_id IS NOT NULL", name="ck_room_event_root"
        ),
        sa.CheckConstraint(
            "object_version > 0 AND (attempt_no IS NULL OR attempt_no > 0)",
            name="ck_room_event_object_version",
        ),
        sa.CheckConstraint(
            "seq > 0 AND ordinal >= 0 AND frame >= 0", name="ck_room_event_position"
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id"],
            ["room_assignments.id", "room_assignments.room_id", "room_assignments.request_id"],
            name="fk_room_event_assignment",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "room_id"],
            ["room_requests.id", "room_requests.room_id"],
            name="fk_room_event_request",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "message_id", "message_version"],
            [
                "room_message_versions.room_id",
                "room_message_versions.message_id",
                "room_message_versions.version",
            ],
            name="fk_room_event_version",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_events_room_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "room_id", "origin_kind", "origin_id", "ordinal", "frame", name="uq_room_event_origin"
        ),
        sa.UniqueConstraint("room_id", "seq", name="uq_room_event_seq"),
    )
    op.create_index(
        "ix_room_event_assignment", "room_events", ["room_id", "assignment_id", "seq"], unique=False
    )


def upgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        # A migration must backfill every tenant or fail before modifying their data.
        op.execute("SET LOCAL row_security = off")
    _create_journal()
    with op.batch_alter_table("rooms") as batch:
        batch.add_column(
            sa.Column("journal_seq", sa.BigInteger(), nullable=False, server_default="0")
        )
        batch.add_column(
            sa.Column(
                "journal_visibility_version", sa.BigInteger(), nullable=False, server_default="0"
            )
        )
        batch.create_check_constraint(
            "ck_room_journal_counter", "journal_seq >= 0 AND journal_visibility_version >= 0"
        )
    with op.batch_alter_table("room_messages") as batch:
        batch.add_column(sa.Column("current_version", sa.Integer()))
        batch.add_column(sa.Column("reply_to_message_id", sa.Uuid()))
        batch.add_column(
            sa.Column("author_kind", sa.String(12), nullable=False, server_default="human")
        )
        batch.add_column(sa.Column("author_name_snapshot", sa.String(200)))
        batch.add_column(sa.Column("author_room_agent_id", sa.Uuid()))
        batch.create_check_constraint(
            "ck_room_message_author_kind", "author_kind IN ('human','agent','system')"
        )
        batch.create_foreign_key(
            "fk_room_message_reply",
            "room_messages",
            ["reply_to_message_id", "room_id"],
            ["id", "room_id"],
            **_DEFERRED,
        )
        batch.create_foreign_key(
            "fk_room_message_current_version",
            "room_message_versions",
            ["room_id", "id", "current_version"],
            ["room_id", "message_id", "version"],
            **_DEFERRED,
        )
    with op.batch_alter_table("room_requests") as batch:
        batch.add_column(sa.Column("input_version", sa.Integer()))
        batch.create_foreign_key(
            "fk_room_request_input_version",
            "room_message_versions",
            ["room_id", "message_id", "input_version"],
            ["room_id", "message_id", "version"],
            **_DEFERRED,
        )
        batch.create_unique_constraint(
            "uq_room_request_input_message", ["id", "room_id", "message_id"]
        )
    with op.batch_alter_table("room_assignments") as batch:
        batch.add_column(sa.Column("input_message_id", sa.Uuid()))
        batch.add_column(sa.Column("input_version", sa.Integer()))
        batch.create_check_constraint(
            "ck_room_assignment_input_version",
            "(input_message_id IS NULL) = (input_version IS NULL)",
        )
        batch.create_foreign_key(
            "fk_room_assignment_input_version",
            "room_message_versions",
            ["room_id", "input_message_id", "input_version"],
            ["room_id", "message_id", "version"],
            **_DEFERRED,
        )
        batch.create_foreign_key(
            "fk_room_assignment_input_message",
            "room_requests",
            ["request_id", "room_id", "input_message_id"],
            ["id", "room_id", "message_id"],
            **_DEFERRED,
        )
    # A migrated i72 message is valid historical input. Publication requires a new admitted receipt.
    op.execute("""
        INSERT INTO room_message_versions
          (id,room_id,org_id,tenant_id,message_id,version,state,body,body_digest,policy_version,
           policy_semantic_digest,detector_version,target_agent_ids,created_at)
        SELECT id,room_id,org_id,tenant_id,id,1,'posted',body,body_digest,policy_version,
               policy_semantic_digest,detector_version,target_agent_ids,created_at
        FROM room_messages
    """)
    op.execute("UPDATE room_messages SET current_version=1")
    op.execute("UPDATE room_requests SET input_version=1")
    op.execute("""
        UPDATE room_assignments SET input_version=1, input_message_id=(
          SELECT message_id FROM room_requests WHERE id=room_assignments.request_id)
    """)
    if db.dialect.name == "postgresql":
        # Resolve the new deferrable references before installing UPDATE triggers.
        op.execute("SET CONSTRAINTS ALL IMMEDIATE")
        _policies()
    _guards()


def _policies() -> None:
    db = op.get_bind()
    quote = db.dialect.identifier_preparer.quote
    role = app_role(db)
    tenant = "nullif(current_setting('app.tenant_id', true), '')::uuid"
    scope = f"(current_setting('app.scope', true) = 'platform') OR tenant_id = {tenant}"
    for table in _TABLES:
        for sql in create_policy_sql(quote, TablePolicy(table, scope, scope)):
            op.execute(sa.text(sql))
        if role:
            op.execute(
                sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(table)} TO {quote(role)}")
            )
    if settings.db_rls_enabled:
        for sql in enable_sql(quote, _TABLES):
            op.execute(sa.text(sql))


def _guards() -> None:
    postgres = op.get_bind().dialect.name == "postgresql"
    # The command's immutable identity is committed with its result. Only its initial
    # transition from no result to the final stable references is writable.
    identity = (
        "id",
        "room_id",
        "tenant_id",
        "org_id",
        "actor_user_id",
        "member_period_id",
        "command_id",
        "operation",
        "request_digest",
        "digest_version",
        "created_at",
    )
    receipt = "OLD.result IS NOT NULL OR NEW.result IS NULL OR " + " OR ".join(
        f"OLD.{key} IS DISTINCT FROM NEW.{key}" for key in identity
    )
    rules = {
        "room_command_receipts": receipt,
        "room_events": "TRUE",
        "room_message_versions": "TRUE",
        "room_requests": (
            "OLD.input_version IS NOT NULL AND NEW.input_version IS DISTINCT FROM OLD.input_version"
        ),
        "room_assignments": (
            "OLD.input_version IS NOT NULL AND (NEW.input_version IS DISTINCT FROM "
            "OLD.input_version OR NEW.input_message_id IS DISTINCT FROM OLD.input_message_id)"
        ),
    }
    for table, condition in rules.items():
        trigger = (
            f"CREATE TRIGGER ck_{table}_journal_immutable BEFORE UPDATE ON {table} "
            f"FOR EACH ROW WHEN ({condition}) "
        )
        if postgres:
            op.execute(trigger + "EXECUTE FUNCTION moldy_immutable_room_execution()")
        elif op.get_bind().dialect.name == "sqlite":
            op.execute(
                trigger + "BEGIN SELECT RAISE(ABORT,'Room journal identity is immutable'); END"
            )


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        op.execute("SET LOCAL row_security = off")
        op.execute(
            "LOCK TABLE rooms, room_messages, room_requests, room_assignments, room_events, "
            "room_message_versions, room_command_receipts IN ACCESS EXCLUSIVE MODE"
        )
    if db.scalar(
        sa.text("""
        SELECT EXISTS(SELECT 1 FROM room_command_receipts) OR EXISTS(SELECT 1 FROM room_events)
        OR EXISTS(SELECT 1 FROM room_message_versions WHERE version <> 1 OR receipt_id IS NOT NULL)
        OR EXISTS(SELECT 1 FROM rooms WHERE journal_seq <> 0 OR journal_visibility_version <> 0)
        OR EXISTS(SELECT 1 FROM room_messages WHERE reply_to_message_id IS NOT NULL OR
          author_name_snapshot IS NOT NULL OR author_kind <> 'human'
          OR author_room_agent_id IS NOT NULL)
    """)
    ):
        raise RuntimeError("Archive Room journal data before downgrading i73_room_journal")
    for table in ("room_assignments", "room_requests", *_TABLES):
        suffix = f" ON {table}" if db.dialect.name == "postgresql" else ""
        op.execute(f"DROP TRIGGER ck_{table}_journal_immutable{suffix}")
    with op.batch_alter_table("room_assignments") as batch:
        batch.drop_constraint("fk_room_assignment_input_version", type_="foreignkey")
        batch.drop_constraint("fk_room_assignment_input_message", type_="foreignkey")
        batch.drop_constraint("ck_room_assignment_input_version", type_="check")
        batch.drop_column("input_message_id")
        batch.drop_column("input_version")
    with op.batch_alter_table("room_requests") as batch:
        batch.drop_constraint("fk_room_request_input_version", type_="foreignkey")
        batch.drop_constraint("uq_room_request_input_message", type_="unique")
        batch.drop_column("input_version")
    with op.batch_alter_table("room_messages") as batch:
        batch.drop_constraint("fk_room_message_reply", type_="foreignkey")
        batch.drop_constraint("fk_room_message_current_version", type_="foreignkey")
        batch.drop_constraint("ck_room_message_author_kind", type_="check")
        for name in (
            "current_version",
            "author_kind",
            "author_room_agent_id",
            "author_name_snapshot",
            "reply_to_message_id",
        ):
            batch.drop_column(name)
    with op.batch_alter_table("rooms") as batch:
        batch.drop_constraint("ck_room_journal_counter", type_="check")
        batch.drop_column("journal_seq")
        batch.drop_column("journal_visibility_version")
    for table in reversed(_TABLES):
        op.drop_table(table)
