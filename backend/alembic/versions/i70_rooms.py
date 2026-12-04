"""Add organization-scoped Rooms, agent participation and version history."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import TablePolicy, create_policy_sql, enable_sql

revision = "i70_rooms"
down_revision = "i69_tenant_role_audit_scope"
branch_labels = None
depends_on = None

_TABLES = (
    "rooms",
    "room_agents",
    "room_instruction_versions",
    "room_file_versions",
    "room_member_periods",
)
_RESOURCE_TYPES_BEFORE = (
    "'agent','skill','tool','mcp_server','mcp_tool','credential','marketplace_item',"
    "'knowledge_base','document','db_connection','db_query_tool','workflow','llm_model'"
)
_RELATIONS_BEFORE = (
    "'consumer','viewer','editor','manager','installer','explorer','blocked','allowed_org'"
)
_ROOM_ROLES = (
    "(resource_type <> 'room' AND relation <> 'member') OR "
    "(resource_type = 'room' AND principal_type IN ('user','group') AND "
    "relation IN ('member','editor','manager'))"
)


def _grant_constraints(*, rooms: bool) -> None:
    types = _RESOURCE_TYPES_BEFORE + (",'room'" if rooms else "")
    relations = _RELATIONS_BEFORE + (",'member'" if rooms else "")
    with op.batch_alter_table("resource_grants") as batch:
        if not rooms:
            batch.drop_constraint("ck_resource_grants_room_roles", type_="check")
        batch.drop_constraint("ck_resource_grants_resource_type", type_="check")
        batch.drop_constraint("ck_resource_grants_relation", type_="check")
        batch.create_check_constraint(
            "ck_resource_grants_resource_type", f"resource_type IN ({types})"
        )
        batch.create_check_constraint("ck_resource_grants_relation", f"relation IN ({relations})")
        if rooms:
            batch.create_check_constraint("ck_resource_grants_room_roles", _ROOM_ROLES)


def _scope_columns() -> list[sa.SchemaItem]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
    ]


def _child_scope(table: str) -> list[sa.SchemaItem]:
    return [
        *_scope_columns(),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name=f"fk_{table}_room_scope",
            ondelete="CASCADE",
        ),
    ]


def _timestamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _actor(name: str, fk_name: str) -> sa.Column:
    return sa.Column(
        name, sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL", name=fk_name), nullable=True
    )


def upgrade() -> None:
    _grant_constraints(rooms=True)
    with op.batch_alter_table("agents") as batch:
        batch.create_unique_constraint("uq_agents_room_scope", ["id", "org_id", "tenant_id"])
    op.create_table(
        "rooms",
        *_scope_columns(),
        _actor("user_id", "fk_rooms_owner"),
        sa.Column("name", sa.String(200)),
        sa.Column("purpose", sa.Text()),
        sa.Column("response_mode", sa.String(24), server_default="mention_only", nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        _timestamp("last_activity_at"),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_rooms_tenant", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "tenant_id"],
            ["organizations.id", "organizations.tenant_id"],
            name="fk_rooms_org_tenant",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("id", "org_id", "tenant_id", name="uq_rooms_scope"),
        sa.CheckConstraint("deleted_at IS NOT NULL OR user_id IS NOT NULL", name="ck_rooms_owner"),
        sa.CheckConstraint("response_mode IN ('mention_only','suggest')", name="ck_rooms_response"),
    )
    op.create_index("ix_rooms_org_activity", "rooms", ["org_id", "last_activity_at", "id"])
    op.create_index("ix_rooms_owner", "rooms", ["user_id", "org_id"])
    op.create_table(
        "room_agents",
        *_child_scope("room_agents"),
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("agents.id", name="fk_room_agents_live_agent", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("agent_id_snapshot", sa.Uuid(), nullable=False),
        sa.Column("agent_name_snapshot", sa.String(100), nullable=False),
        sa.Column("agent_owner_id_snapshot", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(24), server_default="member", nullable=False),
        sa.Column("member_kind", sa.String(24), server_default="moldy_agent", nullable=False),
        sa.Column("remote_ref", sa.Text()),
        _timestamp("created_at"),
        sa.ForeignKeyConstraint(
            ["agent_id", "org_id", "tenant_id"],
            ["agents.id", "agents.org_id", "agents.tenant_id"],
            name="fk_room_agents_agent_scope",
            ondelete="NO ACTION",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.UniqueConstraint("room_id", "agent_id_snapshot", name="uq_room_agents_member"),
        sa.CheckConstraint(
            "agent_id IS NULL OR agent_id = agent_id_snapshot", name="ck_room_agents_snapshot"
        ),
        sa.CheckConstraint(
            "role IN ('member','researcher','writer','reviewer')", name="ck_room_agents_role"
        ),
        sa.CheckConstraint(
            "member_kind = 'moldy_agent' AND remote_ref IS NULL", name="ck_room_agents_local"
        ),
    )
    op.create_index("ix_room_agents_agent", "room_agents", ["agent_id"])
    op.create_table(
        "room_instruction_versions",
        *_child_scope("room_instruction_versions"),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        _actor("created_by", "fk_room_instruction_actor"),
        _timestamp("created_at"),
        sa.UniqueConstraint("room_id", "version", name="uq_room_instruction_version"),
        sa.CheckConstraint("version >= 1", name="ck_room_instruction_version"),
    )
    op.create_table(
        "room_file_versions",
        *_child_scope("room_file_versions"),
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("media_type", sa.String(255), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        _actor("created_by", "fk_room_file_actor"),
        _timestamp("created_at"),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("room_id", "file_id", "version", name="uq_room_file_version"),
        sa.CheckConstraint("version >= 1", name="ck_room_file_version"),
        sa.CheckConstraint("byte_size >= 0", name="ck_room_file_size"),
    )
    op.create_table(
        "room_member_periods",
        *_child_scope("room_member_periods"),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_room_period_member"),
            nullable=False,
        ),
        _timestamp("joined_at"),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("valid_until", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "ended_at IS NULL OR ended_at >= joined_at", name="ck_room_period_ended"
        ),
        sa.CheckConstraint(
            "valid_until IS NULL OR valid_until >= joined_at", name="ck_room_period_valid"
        ),
    )
    op.create_index(
        "uq_room_member_period_open",
        "room_member_periods",
        ["room_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
        sqlite_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        "ix_room_member_period_history", "room_member_periods", ["room_id", "user_id", "joined_at"]
    )
    if op.get_bind().dialect.name == "postgresql":
        _install_room_policies()


def _install_room_policies() -> None:
    db = op.get_bind()
    quote = db.dialect.identifier_preparer.quote
    role = app_role(db)
    tenant = "nullif(current_setting('app.tenant_id', true), '')::uuid"
    match = (
        f"(current_setting('app.scope', true) = 'platform') "
        f"OR ({tenant} IS NOT NULL AND tenant_id = {tenant})"
    )
    for table in _TABLES:
        for statement in create_policy_sql(quote, TablePolicy(table, match, match)):
            op.execute(sa.text(statement))
        if role:
            op.execute(
                sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(table)} TO {quote(role)}")
            )
    if settings.db_rls_enabled:
        for statement in enable_sql(quote, _TABLES):
            op.execute(sa.text(statement))


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        # Freeze Room/grant creation while checking all tenants. An underprivileged
        # migration role must fail closed instead of accepting an RLS-filtered count.
        op.execute("SET LOCAL row_security = off")
        op.execute("LOCK TABLE rooms, resource_grants IN ACCESS EXCLUSIVE MODE")
    if db.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM rooms) OR "
            "EXISTS (SELECT 1 FROM resource_grants WHERE resource_type = 'room')"
        )
    ):
        raise RuntimeError("Archive Room data before downgrading i70_rooms")
    for table in reversed(_TABLES):
        op.drop_table(table)
    with op.batch_alter_table("agents") as batch:
        batch.drop_constraint("uq_agents_room_scope", type_="unique")
    _grant_constraints(rooms=False)
