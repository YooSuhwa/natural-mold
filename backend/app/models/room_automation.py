"""Owner-approved fixed-agent Room schedules, webhooks and their deduplicated occurrences."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created, Timestamps
from app.models.room import _room_fk, _RoomChild


class RoomAutomation(_RoomChild, Timestamps, Base):
    __tablename__ = "room_automations"
    __table_args__ = (
        _room_fk("room_automations"),
        UniqueConstraint("id", "room_id", name="uq_room_automation_room"),
        CheckConstraint(
            "kind IN ('schedule','webhook') AND status IN ('active','paused','revoked','finished')",
            name="ck_room_automation_kind_status",
        ),
        CheckConstraint("max_cost_usd > 0", name="ck_room_automation_budget"),
        CheckConstraint("kind = 'webhook' OR token_hash IS NULL", name="ck_room_automation_token"),
        Index(
            "ix_room_automation_due",
            "next_fire_at",
            "id",
            postgresql_where=text("status='active' AND kind='schedule'"),
            sqlite_where=text("status='active' AND kind='schedule'"),
        ),
    )
    user_id: Mapped[UUID] = mapped_column()
    member_period_id: Mapped[UUID] = mapped_column()
    room_agent_id: Mapped[UUID] = mapped_column()
    agent_id: Mapped[UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12), server_default="active")
    name: Mapped[str] = mapped_column(String(100))
    instruction_encrypted: Mapped[str] = mapped_column(Text)
    allowed_credential_ids: Mapped[list[str]] = mapped_column(JSON)
    max_cost_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    schedule: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    next_fire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    token_hash: Mapped[str | None] = mapped_column(String(64))
    consent_digest: Mapped[str] = mapped_column(String(64))


class RoomAutomationEvent(_RoomChild, Created, Base):
    __tablename__ = "room_automation_events"
    __table_args__ = (
        _room_fk("room_automation_events"),
        ForeignKeyConstraint(
            ["automation_id", "room_id"],
            ["room_automations.id", "room_automations.room_id"],
            name="fk_room_automation_event_source",
            ondelete="CASCADE",
        ),
        UniqueConstraint("automation_id", "key_digest", name="uq_room_automation_occurrence"),
        UniqueConstraint("id", "room_id", name="uq_room_automation_event_room"),
    )
    automation_id: Mapped[UUID] = mapped_column()
    key_digest: Mapped[str] = mapped_column(String(64))
