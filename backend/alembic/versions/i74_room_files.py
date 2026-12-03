"""Persist verified file versions, private candidates, room copies and object cleanup leases."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import TablePolicy, create_policy_sql, enable_sql

revision = "i74_room_files"
down_revision = "i73_room_journal"
branch_labels = None
depends_on = None

_TABLES = (
    "room_file_objects",
    "room_file_candidates",
    "room_file_publications",
    "room_message_files",
    "room_message_file_outputs",
)


def upgrade() -> None:
    op.create_index(
        "uq_room_file_version_scope", "room_file_versions", ["room_id", "id"], unique=True
    )
    op.create_table(
        "room_file_objects",
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("cleanup_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "tenant_id"],
            ["organizations.id", "organizations.tenant_id"],
            name="fk_room_file_objects_org_id_organizations",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "room_id", "org_id", "tenant_id", "id", name="uq_room_file_object_scope"
        ),
    )
    op.create_index(
        "ix_room_file_object_cleanup",
        "room_file_objects",
        ["tenant_id", "cleanup_after"],
        unique=False,
    )
    op.create_table(
        "room_file_candidates",
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("result_id", sa.Uuid(), nullable=True),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("member_period_id", sa.Uuid(), nullable=False),
        sa.Column("requester_id", sa.Uuid(), nullable=False),
        sa.Column("object_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("media_type", sa.String(length=255), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("detector_version", sa.String(length=128), nullable=False),
        sa.Column("policy_semantics", sa.String(length=64), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "version >= 1 AND byte_size >= 0 AND length(sha256) = 64",
            name="ck_room_file_candidate_shape",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_file_candidate_work",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_file_candidate_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id", "object_id"],
            [
                "room_file_objects.room_id",
                "room_file_objects.org_id",
                "room_file_objects.tenant_id",
                "room_file_objects.id",
            ],
            name="fk_room_file_candidate_object",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_file_candidates_room_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("object_id", name="uq_room_file_candidate_object"),
        sa.UniqueConstraint("result_id", name="uq_room_file_candidate_result"),
        sa.UniqueConstraint("room_id", "file_id", "version", name="uq_room_file_candidate_version"),
    )
    op.create_index(
        "ix_room_file_candidate_owner",
        "room_file_candidates",
        ["assignment_id", "requester_id", "member_period_id"],
        unique=False,
    )
    op.create_table(
        "room_file_publications",
        sa.Column("object_id", sa.Uuid(), nullable=False),
        sa.Column("receipt_id", sa.Uuid(), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=False),
        sa.Column("source_candidate_id", sa.Uuid(), nullable=True),
        sa.Column("source_assignment_id", sa.Uuid(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("detector_version", sa.String(length=128), nullable=False),
        sa.Column("policy_semantics", sa.String(length=64), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "(source_candidate_id IS NULL) = (source_assignment_id IS NULL)",
            name="ck_room_file_publication_source",
        ),
        sa.CheckConstraint("length(sha256) = 64", name="ck_room_file_publication_hash"),
        sa.ForeignKeyConstraint(
            ["room_id", "id"],
            ["room_file_versions.room_id", "room_file_versions.id"],
            name="fk_room_file_publication_version",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id", "object_id"],
            [
                "room_file_objects.room_id",
                "room_file_objects.org_id",
                "room_file_objects.tenant_id",
                "room_file_objects.id",
            ],
            name="fk_room_file_publication_object",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_file_publications_room_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_file_publish_receipt",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("object_id", name="uq_room_file_published_object"),
        sa.UniqueConstraint("receipt_id", name="uq_room_file_publish_receipt"),
        sa.UniqueConstraint("room_id", "source_candidate_id", name="uq_room_published_candidate"),
    )
    op.create_table(
        "room_message_files",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("message_version", sa.Integer(), nullable=False),
        sa.Column("file_version_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "file_version_id"],
            ["room_file_versions.room_id", "room_file_versions.id"],
            name="fk_room_message_file_version",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "message_id", "message_version"],
            [
                "room_message_versions.room_id",
                "room_message_versions.message_id",
                "room_message_versions.version",
            ],
            name="fk_room_message_file_revision",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_message_files_room_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "room_id",
            "message_id",
            "message_version",
            "file_version_id",
            name="uq_room_message_file",
        ),
    )
    op.create_table(
        "room_message_file_outputs",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("message_version", sa.Integer(), nullable=False),
        sa.Column("result_file_format", sa.String(length=12), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "result_file_format IN ('text','markdown')", name="ck_room_file_output_format"
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "message_id", "message_version"],
            [
                "room_message_versions.room_id",
                "room_message_versions.message_id",
                "room_message_versions.version",
            ],
            name="fk_room_file_output_revision",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_message_file_outputs_room_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("room_id", "message_id", "message_version", name="uq_room_file_output"),
    )
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        quote = db.dialect.identifier_preparer.quote
        role = app_role(db)
        tenant = "nullif(current_setting('app.tenant_id', true), '')::uuid"
        match = (
            "(current_setting('app.scope', true) = 'platform') "
            f"OR ({tenant} IS NOT NULL AND tenant_id = {tenant})"
        )
        for table in _TABLES:
            for statement in create_policy_sql(quote, TablePolicy(table, match, match)):
                op.execute(sa.text(statement))
            if role:
                op.execute(
                    sa.text(
                        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(table)} TO {quote(role)}"
                    )
                )
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, _TABLES):
                op.execute(sa.text(statement))


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        op.execute("SET LOCAL row_security = off")
        tables = ", ".join(_TABLES)
        op.execute(sa.text(f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE"))
    if any(db.scalar(sa.select(sa.literal(1)).select_from(sa.table(t)).limit(1)) for t in _TABLES):
        raise RuntimeError("Remove Room file data with its retention workflow before downgrading")
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.drop_index("uq_room_file_version_scope", table_name="room_file_versions")
