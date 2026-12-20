"""Append-only, body-free receipts for changes to private chat inputs."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.conversation_run import utc_now_naive
from app.models.resource_scope import RequiredOrgScope, resource_scope_constraints


class WebChangeReceipt(RequiredOrgScope, Base):
    __tablename__ = "web_change_receipts"
    __table_args__ = (
        *resource_scope_constraints("web_change_receipts", system=False),
        CheckConstraint(
            "operation IN ('queue_edit','apply','promote','steer')", name="ck_web_change_op"
        ),
        Index("ix_web_change_input", "input_id", "revision"),
        Index("ix_web_change_steer", "steer_id", unique=True),
    )

    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    action_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    operation: Mapped[str] = mapped_column(String(16))
    input_id: Mapped[UUID | None]
    revision: Mapped[int | None]
    target_run_id: Mapped[UUID | None]
    steer_id: Mapped[UUID | None]
    request_digest: Mapped[str] = mapped_column(String(64))
    digest_version: Mapped[str] = mapped_column(String(40))
    value_digest: Mapped[str] = mapped_column(String(64))
    branch_digest: Mapped[str] = mapped_column(String(64))
    source_version: Mapped[str | None] = mapped_column(String(64))
    target_version: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    detector_version: Mapped[str] = mapped_column(String(128))
    outcome: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(default=utc_now_naive)
