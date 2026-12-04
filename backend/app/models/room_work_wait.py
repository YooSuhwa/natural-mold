"""Requester-only question and connection interrupts from a room assignment run."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Timestamps
from app.models.room import _room_fk, _RoomChild


class RoomQuestionWait(_RoomChild, Timestamps, Base):
    __tablename__ = "room_question_waits"
    __table_args__ = (
        _room_fk("room_question_waits"),
        ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_question_waits_assignment",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["request_id", "target_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_question_waits_requester",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_question_waits_paused_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "resumed_run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_question_waits_resumed_run",
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", "interrupt_id", name="uq_room_question_waits_interrupt"),
        CheckConstraint(
            "kind IN ('question', 'connection', 'peer_reply')", name="ck_room_question_waits_kind"
        ),
        CheckConstraint("length(interrupt_id) > 0", name="ck_room_question_waits_interrupt"),
        CheckConstraint(
            "(status = 'pending' AND decided_at IS NULL AND answer_encrypted IS NULL"
            " AND resumed_run_id IS NULL) OR"
            " (status = 'answered' AND decided_at IS NOT NULL AND answer_encrypted IS NOT NULL"
            " AND resumed_run_id IS NULL) OR"
            " (status = 'resumed' AND decided_at IS NOT NULL AND answer_encrypted IS NULL"
            " AND resumed_run_id IS NOT NULL AND resumed_run_id <> run_id) OR"
            " (status IN ('expired', 'canceled') AND answer_encrypted IS NULL"
            " AND resumed_run_id IS NULL)",
            name="ck_room_question_waits_state",
        ),
        Index("ix_room_question_waits_due", "status", "expires_at"),
        Index("ix_room_question_waits_assignment", "assignment_id", "status"),
    )

    request_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column()
    assignment_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    interrupt_id: Mapped[str] = mapped_column(String(200))
    target_user_id: Mapped[UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Keep the admitted answer only between the decision and the deferred resume.
    answer_encrypted: Mapped[str | None] = mapped_column(Text)
    resumed_run_id: Mapped[UUID | None] = mapped_column()
