"""Ordered, idempotent text directives addressed to an existing chat run."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.conversation_run import utc_now_naive
from app.models.resource_scope import RequiredOrgScope, resource_scope_constraints


class ConversationRunSteer(RequiredOrgScope, Base):
    __tablename__ = "conversation_run_steers"
    __table_args__ = (
        *resource_scope_constraints("conversation_run_steers", system=False),
        UniqueConstraint("conversation_id", "client_request_id", name="uq_run_steers_request"),
        UniqueConstraint("conversation_id", "sequence", name="uq_run_steers_sequence"),
        UniqueConstraint("queued_input_id", name="uq_run_steers_queued_input"),
        CheckConstraint("sequence >= 1", name="ck_run_steers_sequence"),
        CheckConstraint("length(text) BETWEEN 1 AND 12000", name="ck_run_steers_text_length"),
        CheckConstraint(
            "status IN ('pending', 'held', 'applied', 'queued', 'needs_review')",
            name="ck_run_steers_status",
        ),
        CheckConstraint(
            "(status = 'queued') = (queued_input_id IS NOT NULL)", name="ck_run_steers_queue"
        ),
        CheckConstraint(
            "(status = 'applied') = (applied_at IS NOT NULL)", name="ck_run_steers_applied"
        ),
        CheckConstraint(
            "source IN ('user_steer', 'subagent_result', 'parent_instruction', "
            "'conversation_message', 'conversation_reply')",
            name="ck_run_steers_source",
        ),
        CheckConstraint(
            "reply_state IS NULL OR reply_state IN ('expected', 'sent')",
            name="ck_conversation_run_steers_reply_state",
        ),
        Index(
            "ix_run_steers_sender_run",
            "sender_run_id",
            sqlite_where=sql_text("sender_run_id IS NOT NULL"),
            postgresql_where=sql_text("sender_run_id IS NOT NULL"),
        ),
        Index(
            "ix_run_steers_reply",
            "conversation_id",
            sqlite_where=sql_text("reply_state = 'expected'"),
            postgresql_where=sql_text("reply_state = 'expected'"),
        ),
        Index("ix_run_steers_delivery", "run_id", "status", "sequence"),
        Index(
            "uq_run_steers_delivery",
            "conversation_id",
            "source",
            "delivery_key",
            unique=True,
            sqlite_where=sql_text("delivery_key IS NOT NULL"),
            postgresql_where=sql_text("delivery_key IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    run_id: Mapped[UUID] = mapped_column(ForeignKey("conversation_runs.id", ondelete="CASCADE"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    client_request_id: Mapped[UUID]
    queue_if_completed: Mapped[bool | None]
    sequence: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    # ``user_steer`` is what the user typed; the rest was put here by an agent.
    source: Mapped[str] = mapped_column(
        String(30), default="user_steer", server_default="user_steer"
    )
    sender_conversation_id: Mapped[UUID | None]
    sender_run_id: Mapped[UUID | None]
    sender_task_id: Mapped[UUID | None]
    delivery_key: Mapped[str | None] = mapped_column(String(200))
    reply_state: Mapped[str | None] = mapped_column(String(10))
    # Uploads of this conversation the instruction refers to, in the order sent (as strings).
    attachment_ids: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, server_default=sql_text("'[]'")
    )
    # The image destination allowed when the instruction was accepted.
    image_description_admission: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    # Referenced resources as frozen at acceptance (``FrozenChatResourceContext``).
    resource_context: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    created_at: Mapped[datetime] = mapped_column(default=utc_now_naive)
    # A claim commits before the middleware supplies any text to the graph. An unfinished
    # claim requires checkpoint reconciliation before a successor can receive the text.
    source_branch_checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    approval_run_id: Mapped[UUID | None]
    approval_interrupt_ids: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    refused_text_digest: Mapped[str | None] = mapped_column(String(64))
    delivery_started_at: Mapped[datetime | None]
    applied_at: Mapped[datetime | None]
    queued_input_id: Mapped[UUID | None] = mapped_column(ForeignKey("conversation_run_inputs.id"))
