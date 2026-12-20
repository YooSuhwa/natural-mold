from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.conversation_run import utc_now_naive

REFUSED_PAYLOAD_DIGEST = "_moldy_refused_payload"

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


class ConversationRunInput(Base):
    """Durable user input waiting to be bound to one conversation run."""

    __tablename__ = "conversation_run_inputs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["execution_request_id", "conversation_id"],
            ["execution_requests.request_id", "execution_requests.conversation_id"],
            name="fk_input_execution",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("uq_execution_input", "id", "conversation_id", unique=True),
        Index("uq_room_input_run", "id", "conversation_id", "run_id", unique=True),
        Index("uq_room_input_delivery", "id", "conversation_id", "delivery_key", unique=True),
        UniqueConstraint(
            "conversation_id",
            "client_request_id",
            name="uq_conversation_run_inputs_request",
        ),
        UniqueConstraint("run_id", name="uq_conversation_run_inputs_run"),
        CheckConstraint(
            "status IN ('pending', 'claimed', 'canceled', 'failed')",
            name="ck_conversation_run_inputs_status",
        ),
        CheckConstraint(
            "revision >= 1 AND position >= 1",
            name="ck_conversation_run_inputs_revision_position",
        ),
        CheckConstraint(
            """
            (
                admission_policy_version IS NULL AND admission_inspection_status IS NULL
                AND admission_detector_version IS NULL AND admission_policy_snapshot IS NULL
            ) OR (
                admission_policy_version IS NOT NULL AND length(admission_policy_version) = 64
                AND admission_inspection_status IS NOT NULL
                AND (
                    admission_policy_snapshot IS NULL OR (
                        (admission_policy_snapshot ->> 'version') IS NOT NULL
                        AND (admission_policy_snapshot ->> 'version') = admission_policy_version
                    )
                )
                AND (
                    (
                        admission_inspection_status = 'not_required'
                        AND admission_detector_version IS NULL
                    )
                    OR (
                        admission_inspection_status = 'complete'
                        AND admission_policy_snapshot IS NOT NULL
                        AND admission_detector_version IS NOT NULL
                        AND length(admission_detector_version) > 0
                        AND (admission_policy_snapshot ->> 'detector_version') IS NOT NULL
                        AND admission_detector_version =
                            (admission_policy_snapshot ->> 'detector_version')
                    )
                )
            )
            """,
            name="ck_run_inputs_admission_pin",
        ),
        CheckConstraint(
            "(status IN ('pending', 'canceled') AND run_id IS NULL) OR "
            "(status IN ('claimed', 'failed') AND run_id IS NOT NULL)",
            name="ck_conversation_run_inputs_binding",
        ),
        Index(
            "uq_conversation_run_inputs_delivery",
            "conversation_id",
            "source",
            "delivery_key",
            unique=True,
            sqlite_where=text("delivery_key IS NOT NULL"),
            postgresql_where=text("delivery_key IS NOT NULL"),
        ),
        CheckConstraint(
            "reply_state IS NULL OR reply_state IN ('expected', 'sent')",
            name="ck_conversation_run_inputs_reply_state",
        ),
        Index(
            "ix_conversation_run_inputs_sender_run",
            "sender_run_id",
            sqlite_where=text("sender_run_id IS NOT NULL"),
            postgresql_where=text("sender_run_id IS NOT NULL"),
        ),
        Index(
            "ix_conversation_run_inputs_reply",
            "conversation_id",
            sqlite_where=text("reply_state = 'expected'"),
            postgresql_where=text("reply_state = 'expected'"),
        ),
        Index(
            "ix_conversation_run_inputs_pending_order",
            "conversation_id",
            "status",
            "priority",
            "position",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="SET NULL"), nullable=True
    )
    execution_request_id: Mapped[uuid.UUID | None]
    web_change_id: Mapped[uuid.UUID | None]
    client_request_id: Mapped[str] = mapped_column(String(200), nullable=False)
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    input_payload: Mapped[dict[str, JsonValue]] = mapped_column(JSON, nullable=False)
    admission_policy_version: Mapped[str | None] = mapped_column(String(64))
    admission_inspection_status: Mapped[str | None] = mapped_column(String(24))
    admission_detector_version: Mapped[str | None] = mapped_column(String(128))
    admission_policy_snapshot: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    attachment_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    image_description_admission: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    checkpoint_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sender_conversation_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    sender_run_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    sender_task_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    delivery_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reply_state: Mapped[str | None] = mapped_column(String(10), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utc_now_naive, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=utc_now_naive,
        onupdate=utc_now_naive,
        nullable=False,
    )
