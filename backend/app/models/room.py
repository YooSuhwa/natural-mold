"""Organization-scoped rooms and the versions and membership history they own."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created, Identity, Timestamps
from app.models.resource_scope import RequiredOrgScope, resource_scope_constraints


class Room(Identity, Timestamps, RequiredOrgScope, Base):
    __tablename__ = "rooms"
    __table_args__ = (
        *resource_scope_constraints("rooms", system=False),
        UniqueConstraint("id", "org_id", "tenant_id", name="uq_rooms_scope"),
        CheckConstraint("deleted_at IS NOT NULL OR user_id IS NOT NULL", name="ck_rooms_owner"),
        CheckConstraint(
            "response_mode IN ('mention_only','suggest','automatic')", name="ck_rooms_response"
        ),
        CheckConstraint(
            "journal_seq >= 0 AND journal_visibility_version >= 0", name="ck_room_journal_counter"
        ),
        CheckConstraint("work_generation >= 0", name="ck_rooms_work_generation"),
        CheckConstraint("metadata_version >= 0", name="ck_rooms_metadata_version"),
        CheckConstraint("spend_cap_usd IS NULL OR spend_cap_usd >= 0", name="ck_rooms_spend_cap"),
        Index("ix_rooms_org_activity", "org_id", "last_activity_at", "id"),
        Index("ix_rooms_owner", "user_id", "org_id"),
        Index(
            "ix_rooms_membership_check",
            "membership_check_at",
            "id",
            postgresql_where=text("membership_check_at IS NOT NULL"),
            sqlite_where=text("membership_check_at IS NOT NULL"),
        ),
    )

    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="fk_rooms_owner")
    )
    name: Mapped[str | None] = mapped_column(String(200))
    purpose: Mapped[str | None] = mapped_column(Text)
    metadata_version: Mapped[int] = mapped_column(server_default="0")
    journal_seq: Mapped[int] = mapped_column(BigInteger, server_default="0")
    journal_visibility_version: Mapped[int] = mapped_column(BigInteger, server_default="0")
    work_generation: Mapped[int] = mapped_column(server_default="0")
    spend_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    response_mode: Mapped[str] = mapped_column(String(24), server_default="mention_only")
    # Only room-visible activity may advance the shared list ordering.
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    membership_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class _RoomChild(Identity, RequiredOrgScope):
    room_id: Mapped[UUID] = mapped_column()


def _room_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["room_id", "org_id", "tenant_id"],
        ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
        name=f"fk_{table}_room_scope",
        ondelete="CASCADE",
    )


class RoomAgent(_RoomChild, Created, Base):
    __tablename__ = "room_agents"
    __table_args__ = (
        _room_fk("room_agents"),
        ForeignKeyConstraint(
            ["agent_id", "org_id", "tenant_id"],
            ["agents.id", "agents.org_id", "agents.tenant_id"],
            name="fk_room_agents_agent_scope",
            ondelete="NO ACTION",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("room_id", "agent_id_snapshot", name="uq_room_agents_member"),
        CheckConstraint(
            "agent_id IS NULL OR agent_id = agent_id_snapshot", name="ck_room_agents_snapshot"
        ),
        Index("ix_room_agents_agent", "agent_id"),
        Index(
            "uq_room_agents_team_lead",
            "room_id",
            unique=True,
            postgresql_where=text("is_team_lead"),
            sqlite_where=text("is_team_lead"),
        ),
        CheckConstraint(
            "role IN ('member','researcher','writer','reviewer')", name="ck_room_agents_role"
        ),
        CheckConstraint(
            "member_kind = 'moldy_agent' AND remote_ref IS NULL", name="ck_room_agents_local"
        ),
    )

    # Purging the agent clears the live reference. Its compound scope check runs
    # after that action, leaving the room and its admission snapshots intact.
    agent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL", name="fk_room_agents_live_agent")
    )
    agent_id_snapshot: Mapped[UUID] = mapped_column()
    agent_name_snapshot: Mapped[str] = mapped_column(String(100))
    agent_owner_id_snapshot: Mapped[UUID] = mapped_column()
    member_kind: Mapped[str] = mapped_column(String(24), server_default="moldy_agent")
    remote_ref: Mapped[str | None] = mapped_column(Text)
    is_team_lead: Mapped[bool] = mapped_column(default=False, server_default=false())
    role: Mapped[str] = mapped_column(String(24), server_default="member")


class RoomInstructionVersion(_RoomChild, Created, Base):
    __tablename__ = "room_instruction_versions"
    __table_args__ = (
        _room_fk("room_instruction_versions"),
        UniqueConstraint("room_id", "version", name="uq_room_instruction_version"),
        UniqueConstraint("room_id", "id", name="uq_room_instruction_scope"),
        UniqueConstraint("receipt_id", name="uq_room_instruction_receipt"),
        ForeignKeyConstraint(
            ["room_id", "receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_instruction_receipt",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("version >= 1", name="ck_room_instruction_version"),
        CheckConstraint(
            "(receipt_id IS NULL AND body_digest IS NULL AND policy_version IS NULL "
            "AND policy_semantic_digest IS NULL AND detector_version IS NULL) OR "
            "(receipt_id IS NOT NULL AND body_digest IS NOT NULL AND policy_version IS NOT NULL "
            "AND policy_semantic_digest IS NOT NULL AND detector_version IS NOT NULL)",
            name="ck_room_instruction_proof",
        ),
    )

    version: Mapped[int] = mapped_column()
    body: Mapped[str] = mapped_column(Text)
    receipt_id: Mapped[UUID | None] = mapped_column()
    body_digest: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str | None] = mapped_column(String(64))
    policy_semantic_digest: Mapped[str | None] = mapped_column(String(64))
    detector_version: Mapped[str | None] = mapped_column(String(128))
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="fk_room_instruction_actor")
    )


class RoomFileVersion(_RoomChild, Created, Base):
    __tablename__ = "room_file_versions"
    __table_args__ = (
        _room_fk("room_file_versions"),
        Index("uq_room_file_version_scope", "room_id", "id", unique=True),
        UniqueConstraint("room_id", "file_id", "version", name="uq_room_file_version"),
        CheckConstraint("version >= 1", name="ck_room_file_version"),
        CheckConstraint("byte_size >= 0", name="ck_room_file_size"),
    )

    file_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column()
    name: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(255))
    byte_size: Mapped[int] = mapped_column(BigInteger)
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="fk_room_file_actor")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RoomMemberPeriod(_RoomChild, Base):
    """Continuity of net membership for notifications and unread state (R23)."""

    __tablename__ = "room_member_periods"
    __table_args__ = (
        _room_fk("room_member_periods"),
        Index(
            "uq_room_member_period_open",
            "room_id",
            "user_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
        Index("uq_room_period_read_scope", "id", "room_id", "org_id", "tenant_id", unique=True),
        Index("ix_room_member_period_history", "room_id", "user_id", "joined_at"),
        CheckConstraint("ended_at IS NULL OR ended_at >= joined_at", name="ck_room_period_ended"),
        CheckConstraint(
            "valid_until IS NULL OR valid_until >= joined_at", name="ck_room_period_valid"
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", name="fk_room_period_member")
    )
    joined_seq: Mapped[int] = mapped_column(BigInteger, server_default="0")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Open periods expire at the last covered deadline even before the worker
    # sets ended_at. An unbounded access path leaves valid_until NULL.
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Per-source authorization evidence and its expiry. SQL NULL means the
    # period has no confirmation (legacy owner or an interval created at i70).
    confirmed_sources: Mapped[dict[str, str | None] | None] = mapped_column(JSON(none_as_null=True))
