"""A pending spend payload becomes a compact receipt in the aggregate transaction."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Numeric, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SpendEvent(Base):
    __tablename__ = "spend_events"

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    usage_id: Mapped[UUID | None] = mapped_column(index=True)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    org_id: Mapped[UUID | None] = mapped_column()
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    model_id: Mapped[UUID | None] = mapped_column(ForeignKey("models.id", ondelete="SET NULL"))
    spent_on: Mapped[date | None] = mapped_column()
    tokens_in: Mapped[int | None] = mapped_column()
    tokens_out: Mapped[int | None] = mapped_column()
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    request_count: Mapped[int | None] = mapped_column()
    attempts: Mapped[int] = mapped_column(server_default="0")
    purpose: Mapped[str | None] = mapped_column()
    cost_source: Mapped[str | None] = mapped_column()

    __table_args__ = (
        Index("ix_spend_events_caller_day", user_id, spent_on),
        Index(
            "ix_spend_events_pending", tenant_id, created_at, postgresql_where=settled_at.is_(None)
        ),
    )
