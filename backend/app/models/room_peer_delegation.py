"""Private receipt for a Room agent asking another participant to do work."""

from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created
from app.models.room import _room_fk, _RoomChild


class RoomPeerDelegation(_RoomChild, Created, Base):
    __tablename__ = "room_peer_delegations"
    __table_args__ = (
        _room_fk("room_peer_delegations"),
        ForeignKeyConstraint(
            ["parent_assignment_id", "room_id", "request_id", "parent_task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_peer_parent",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["child_assignment_id", "room_id", "request_id", "child_task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_peer_child",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("parent_assignment_id", "call_digest", name="uq_room_peer_call"),
        UniqueConstraint("child_task_id", name="uq_room_peer_child_task"),
        CheckConstraint("depth > 0 AND owner_generation > 0", name="ck_room_peer_origin"),
        CheckConstraint(
            "length(call_digest) = 64 AND length(argument_digest) = 64 "
            "AND length(policy_digest) = 64 AND length(question_encrypted) > 0",
            name="ck_room_peer_evidence",
        ),
        CheckConstraint(
            "(child_assignment_id IS NULL) = (child_task_id IS NULL) AND "
            "(child_task_id IS NULL OR child_task_id <> parent_task_id)",
            name="ck_room_peer_tasks",
        ),
        CheckConstraint(
            "status IN ('approval','accepted','waiting','replied','delivered','closed') "
            "AND (status NOT IN ('waiting','replied','delivered') OR child_task_id IS NOT NULL) "
            "AND (status NOT IN ('approval','accepted') OR child_task_id IS NULL)",
            name="ck_room_peer_status",
        ),
    )
    request_id: Mapped[UUID] = mapped_column()
    parent_task_id: Mapped[UUID] = mapped_column()
    parent_assignment_id: Mapped[UUID] = mapped_column()
    # Preserve the originating worker identity across physical run retention.
    parent_run_id: Mapped[UUID] = mapped_column()
    owner_generation: Mapped[int] = mapped_column()
    target_roster_id: Mapped[UUID] = mapped_column()
    target_agent_id: Mapped[UUID] = mapped_column()
    child_task_id: Mapped[UUID | None] = mapped_column()
    child_assignment_id: Mapped[UUID | None] = mapped_column()
    public_summary: Mapped[bool] = mapped_column(server_default=false())
    public_question: Mapped[bool] = mapped_column(server_default=false())
    reply_result_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "room_assignment_results.id", name="fk_room_peer_reply_result", ondelete="SET NULL"
        )
    )
    depth: Mapped[int] = mapped_column()
    call_digest: Mapped[str] = mapped_column(String(64))
    argument_digest: Mapped[str] = mapped_column(String(64))
    policy_digest: Mapped[str] = mapped_column(String(64))
    question_encrypted: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))
