"""The admitted final assistant text for one physical Room execution."""

from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.engine.default import DefaultExecutionContext
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created
from app.models.room import _room_fk, _RoomChild


def room_trace_message_key(context: DefaultExecutionContext) -> str:
    return str(context.get_current_parameters()["run_id"])


class RoomAssignmentResult(_RoomChild, Created, Base):
    __tablename__ = "room_assignment_results"
    __table_args__ = (
        _room_fk("room_assignment_results"),
        ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id"],
            ["room_assignments.id", "room_assignments.room_id", "room_assignments.request_id"],
            name="fk_room_result_assignment",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_result_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["trace_id", "conversation_id", "trace_message_key"],
            [
                "message_events.id",
                "message_events.conversation_id",
                "message_events.assistant_msg_id",
            ],
            name="fk_room_result_trace",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["room_id", "approved_receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_result_receipt",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "version = 1 AND ordinal > 0 AND frame >= 0", name="ck_room_result_version"
        ),
        CheckConstraint(
            "(approved_receipt_id IS NULL AND approved_body IS NULL AND "
            "approved_policy_version IS NULL) OR (approved_receipt_id IS NOT NULL AND "
            "approved_body IS NOT NULL AND length(approved_body) > 0 AND "
            "approved_policy_version IS NOT NULL AND length(approved_policy_version) > 0)",
            name="ck_room_result_approved_copy",
        ),
        CheckConstraint(
            "replace(trace_message_key, '-', '') = replace(CAST(run_id AS VARCHAR(36)), '-', '')",
            name="ck_room_result_trace_run",
        ),
        CheckConstraint(
            "length(body) > 0 AND length(policy_version) > 0 AND "
            "length(source_policy_version) > 0 AND length(policy_semantic_digest) = 64 AND "
            "length(detector_version) > 0",
            name="ck_room_result_admission",
        ),
        UniqueConstraint("room_id", "id", name="uq_room_result_scope"),
        UniqueConstraint("run_id", name="uq_room_result_run"),
        UniqueConstraint("approved_receipt_id", name="uq_room_result_receipt"),
        Index("ix_room_result_attempt", "room_id", "assignment_id"),
    )

    request_id: Mapped[UUID] = mapped_column()
    assignment_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    trace_id: Mapped[UUID] = mapped_column()
    trace_message_key: Mapped[str] = mapped_column(String(64), default=room_trace_message_key)
    ordinal: Mapped[int] = mapped_column(BigInteger)
    frame: Mapped[int] = mapped_column(server_default="0")
    version: Mapped[int] = mapped_column(server_default="1")
    body: Mapped[str] = mapped_column(Text)
    source_policy_version: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    policy_semantic_digest: Mapped[str] = mapped_column(String(64))
    detector_version: Mapped[str] = mapped_column(String(128))
    was_room_safe: Mapped[bool] = mapped_column(server_default=false())
    approved_body: Mapped[str | None] = mapped_column(Text)
    approved_policy_version: Mapped[str | None] = mapped_column(String(64))
    approved_receipt_id: Mapped[UUID | None] = mapped_column()
