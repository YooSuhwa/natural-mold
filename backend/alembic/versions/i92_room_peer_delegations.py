"""Keep peer tool call receipts under the originating Room assignment."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i92_room_peer_delegations"
down_revision = "i91_room_auto_mode"
branch_labels = None
depends_on = None

_TABLE = "room_peer_delegations"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("parent_task_id", sa.Uuid(), nullable=False),
        sa.Column("parent_assignment_id", sa.Uuid(), nullable=False),
        sa.Column("parent_run_id", sa.Uuid(), nullable=False),
        sa.Column("owner_generation", sa.Integer(), nullable=False),
        sa.Column("target_roster_id", sa.Uuid(), nullable=False),
        sa.Column("target_agent_id", sa.Uuid(), nullable=False),
        sa.Column("child_task_id", sa.Uuid(), nullable=True),
        sa.Column("child_assignment_id", sa.Uuid(), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("call_digest", sa.String(64), nullable=False),
        sa.Column("argument_digest", sa.String(64), nullable=False),
        sa.Column("policy_digest", sa.String(64), nullable=False),
        sa.Column("question_encrypted", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_peer_delegations_room_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_assignment_id", "room_id", "request_id", "parent_task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_peer_parent",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["child_assignment_id", "room_id", "request_id", "child_task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_peer_child",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.UniqueConstraint("parent_assignment_id", "call_digest", name="uq_room_peer_call"),
        sa.UniqueConstraint("child_task_id", name="uq_room_peer_child_task"),
        sa.CheckConstraint("depth > 0 AND owner_generation > 0", name="ck_room_peer_origin"),
        sa.CheckConstraint(
            "length(call_digest) = 64 AND length(argument_digest) = 64 "
            "AND length(policy_digest) = 64 AND length(question_encrypted) > 0",
            name="ck_room_peer_evidence",
        ),
        sa.CheckConstraint(
            "(child_assignment_id IS NULL) = (child_task_id IS NULL) AND "
            "(child_task_id IS NULL OR child_task_id <> parent_task_id)",
            name="ck_room_peer_tasks",
        ),
        sa.CheckConstraint(
            "status IN ('approval','accepted','waiting','replied','delivered','closed') "
            "AND (status NOT IN ('waiting','replied','delivered') OR child_task_id IS NOT NULL) "
            "AND (status NOT IN ('approval','accepted') OR child_task_id IS NULL)",
            name="ck_room_peer_status",
        ),
    )
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        quote = db.dialect.identifier_preparer.quote_identifier
        for statement in create_policy_sql(quote, table_policy(quote, _TABLE)):
            db.exec_driver_sql(statement)
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, (_TABLE,)):
                db.exec_driver_sql(statement)
        if role := app_role(db):
            db.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO {quote(role)}")


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("SET LOCAL row_security = off")
        db.exec_driver_sql("LOCK TABLE room_peer_delegations IN ACCESS EXCLUSIVE MODE")
    if db.scalar(sa.text("SELECT 1 FROM room_peer_delegations LIMIT 1")):
        raise RuntimeError("Retain Room peer delegation receipts before downgrade.")
    op.drop_table(_TABLE)
