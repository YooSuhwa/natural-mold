from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.database import Base

STREAMING_STATUS_VALUES = ("streaming", "completed", "failed")
STREAM_EVENT_ID_MAX_LENGTH = 255


class MessageEvent(Base):
    """SSE event trace for one assistant turn.

    Stores the full event sequence emitted during a single
    ``stream_agent_response`` call, keyed by the assistant message id.
    Foundation for W3-out (resume from ``last_event_id``) and W6 (shared
    page tool/skill chip rendering).

    One row per turn — edits and regenerates produce new rows ordered by
    ``created_at`` rather than overwriting.
    """

    __tablename__ = "message_events"
    __table_args__ = (
        Index(
            "uq_room_result_trace_scope", "id", "conversation_id", "assistant_msg_id", unique=True
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    assistant_msg_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    events: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    last_event_id: Mapped[str | None] = mapped_column(
        String(STREAM_EVENT_ID_MAX_LENGTH), nullable=True
    )
    linked_message_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    ag_ui_display: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True, deferred=True
    )
    external_trace_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    external_trace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    external_trace_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="completed",
        default="completed",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
    )


class MessageEventChunk(Base):
    """Append-only payload chunks for a streaming assistant turn."""

    __tablename__ = "message_event_chunks"
    __table_args__ = (
        UniqueConstraint(
            "message_event_id",
            "first_event_id",
            name="uq_message_event_chunks_event_first_id",
        ),
        Index("ix_message_event_chunks_message_seq", "message_event_id", "seq_start"),
        Index("ix_message_event_chunks_assistant_seq", "assistant_msg_id", "seq_start"),
        Index("ix_message_event_chunks_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    message_event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message_events.id", ondelete="CASCADE"),
        nullable=False,
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    assistant_msg_id: Mapped[str] = mapped_column(String(64), nullable=False)
    seq_start: Mapped[int] = mapped_column(Integer, nullable=False)
    seq_end: Mapped[int] = mapped_column(Integer, nullable=False)
    first_event_id: Mapped[str | None] = mapped_column(
        String(STREAM_EVENT_ID_MAX_LENGTH), nullable=True
    )
    last_event_id: Mapped[str | None] = mapped_column(
        String(STREAM_EVENT_ID_MAX_LENGTH), nullable=True
    )
    event_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    events: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
