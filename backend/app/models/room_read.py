"""Recipient read positions for a room or one followed thread."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.room import _RoomChild


class RoomReadPosition(_RoomChild, Base):
    __tablename__ = "room_read_positions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["period_id", "room_id", "org_id", "tenant_id"],
            [
                "room_member_periods.id",
                "room_member_periods.room_id",
                "room_member_periods.org_id",
                "room_member_periods.tenant_id",
            ],
            ondelete="CASCADE",
            name="fk_room_read_period",
        ),
        ForeignKeyConstraint(
            ["thread_id", "room_id"],
            ["room_messages.id", "room_messages.room_id"],
            ondelete="CASCADE",
            name="fk_room_read_thread",
        ),
        Index(
            "uq_room_read_period",
            "period_id",
            unique=True,
            postgresql_where=text("thread_id IS NULL"),
            sqlite_where=text("thread_id IS NULL"),
        ),
        Index("uq_room_read_thread", "period_id", "thread_id", unique=True),
        CheckConstraint("last_read_seq >= 0", name="ck_room_read_position"),
    )
    period_id: Mapped[UUID] = mapped_column()
    thread_id: Mapped[UUID | None] = mapped_column()
    visibility_digest: Mapped[str] = mapped_column(String(64))
    last_read_seq: Mapped[int] = mapped_column(BigInteger)
    pending: Mapped[list[list[int]]] = mapped_column(JSON, default=list)
    pending_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
