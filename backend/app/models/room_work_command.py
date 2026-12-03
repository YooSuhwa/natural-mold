"""Room-scoped command receipts, requester proposals and deferred rotations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created
from app.models.room import _room_fk, _RoomChild


class RoomWorkCommand(_RoomChild, Created, Base):
    __tablename__ = "room_work_commands"
    __table_args__ = (
        _room_fk("room_work_commands"),
        ForeignKeyConstraint(
            ["task_id", "room_id", "request_id"],
            ["room_tasks.id", "room_tasks.room_id", "room_tasks.request_id"],
            name="fk_room_work_command_task",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["expected_assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_work_command_attempt",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["result_assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_work_command_result",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("result_assignment_id", name="uq_room_work_command_result"),
        UniqueConstraint(
            "room_id", "actor_user_id", "client_request_id", name="uq_room_work_command_key"
        ),
        Index("ix_room_work_command_task", "task_id", "status"),
        Index(
            "ix_room_work_command_recovery",
            "next_check_at",
            "id",
            sqlite_where=text("status IN ('stopping','held','ready')"),
            postgresql_where=text("status IN ('stopping','held','ready')"),
        ),
        CheckConstraint(
            "operation IN ('cancel','retry','reassign','confirm_proposal','reject_proposal',"
            "'confirm_retry','confirm_failure','followup')",
            name="ck_room_work_command_operation",
        ),
        CheckConstraint(
            "status IN ('applied','proposed','accepted','rejected','stopping','superseded',"
            "'result_unknown','held','ready')",
            name="ck_room_work_command_status",
        ),
    )

    request_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column()
    actor_user_id: Mapped[UUID] = mapped_column()
    client_request_id: Mapped[UUID] = mapped_column()
    expected_assignment_id: Mapped[UUID | None] = mapped_column()
    target_agent_id: Mapped[UUID | None] = mapped_column()
    result_assignment_id: Mapped[UUID | None] = mapped_column()
    operation: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24))
    # Immutable request arguments, consent terms and the receipt returned on first acceptance.
    snapshot: Mapped[dict[str, object]] = mapped_column(JSON)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
