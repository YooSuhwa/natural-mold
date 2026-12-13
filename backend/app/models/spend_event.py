"""A pending spend payload becomes a compact receipt in the aggregate transaction."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, DateTime, Index, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SpendEvent(Base):
    __tablename__ = "spend_events"

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "ix_spend_events_pending", tenant_id, created_at, postgresql_where=settled_at.is_(None)
        ),
    )
