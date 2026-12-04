"""Record explicit unattended Room grants and one durable occurrence per external key."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i98_room_automations"
down_revision = "i97_room_collaboration"
branch_labels = None
depends_on = None
_TABLES = ("room_automations", "room_automation_events")


def _scope(table: str):
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name=f"fk_{table}_room_scope",
            ondelete="CASCADE",
        ),
    )


def upgrade() -> None:
    trigger, event = _TABLES
    op.create_table(
        trigger,
        *_scope(trigger),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        *(
            sa.Column(k, sa.Uuid(), nullable=False)
            for k in ("user_id", "member_period_id", "room_agent_id", "agent_id")
        ),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("instruction_encrypted", sa.Text(), nullable=False),
        sa.Column("allowed_credential_ids", sa.JSON(), nullable=False),
        sa.Column("max_cost_usd", sa.Numeric(18, 8), nullable=False),
        sa.Column("schedule", sa.JSON(none_as_null=True)),
        sa.Column("next_fire_at", sa.DateTime(timezone=True)),
        sa.Column("token_hash", sa.String(64)),
        sa.Column("consent_digest", sa.String(64), nullable=False),
        sa.UniqueConstraint("id", "room_id", name="uq_room_automation_room"),
        sa.CheckConstraint(
            "kind IN ('schedule','webhook') AND status IN ('active','paused','revoked','finished')",
            name="ck_room_automation_kind_status",
        ),
        sa.CheckConstraint("max_cost_usd > 0", name="ck_room_automation_budget"),
        sa.CheckConstraint(
            "kind = 'webhook' OR token_hash IS NULL", name="ck_room_automation_token"
        ),
    )
    due = sa.text("status='active' AND kind='schedule'")
    op.create_index(
        "ix_room_automation_due",
        trigger,
        ["next_fire_at", "id"],
        postgresql_where=due,
        sqlite_where=due,
    )
    op.create_table(
        event,
        *_scope(event),
        sa.Column("automation_id", sa.Uuid(), nullable=False),
        sa.Column("key_digest", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["automation_id", "room_id"],
            ["room_automations.id", "room_automations.room_id"],
            name="fk_room_automation_event_source",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("automation_id", "key_digest", name="uq_room_automation_occurrence"),
        sa.UniqueConstraint("id", "room_id", name="uq_room_automation_event_room"),
    )
    op.add_column("room_requests", sa.Column("automation_event_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_room_request_automation_event",
        "room_requests",
        event,
        ["automation_event_id", "room_id"],
        ["id", "room_id"],
    )
    op.create_unique_constraint(
        "uq_room_request_automation_event", "room_requests", ["automation_event_id"]
    )
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        quote = db.dialect.identifier_preparer.quote_identifier
        role = app_role(db)
        for table in _TABLES:
            for statement in create_policy_sql(quote, table_policy(quote, table)):
                db.exec_driver_sql(statement)
            if settings.db_rls_enabled:
                for statement in enable_sql(quote, (table,)):
                    db.exec_driver_sql(statement)
            if role:
                db.exec_driver_sql(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(table)} TO {quote(role)}"
                )


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("SET LOCAL row_security = off")
        db.exec_driver_sql(
            "LOCK TABLE room_automations, room_automation_events IN ACCESS EXCLUSIVE MODE"
        )
    if db.scalar(sa.text("SELECT 1 FROM room_automations LIMIT 1")):
        raise RuntimeError(
            "Retain unattended Room grants and occurrence receipts before downgrade."
        )
    op.drop_constraint("uq_room_request_automation_event", "room_requests", type_="unique")
    op.drop_constraint("fk_room_request_automation_event", "room_requests", type_="foreignkey")
    op.drop_column("room_requests", "automation_event_id")
    for table in reversed(_TABLES):
        op.drop_table(table)
