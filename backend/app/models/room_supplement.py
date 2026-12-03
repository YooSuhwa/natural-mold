"""A checked requester instruction for one Room assignment, independent of its root post."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    DDL,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.migrations.room_supplement_integrity import drop_triggers, sqlite_triggers
from app.models.organization_base import Created
from app.models.room import _room_fk, _RoomChild


class RoomSupplement(_RoomChild, Created, Base):
    __tablename__ = "room_supplements"
    __table_args__ = (
        _room_fk("room_supplements"),
        ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_supplement_attempt",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["request_id", "requester_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_supplement_requester",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_id", "receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_supplement_receipt",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("id", "room_id", "request_id", "task_id", name="uq_room_supplement_task"),
        UniqueConstraint("receipt_id", name="uq_room_supplement_receipt"),
        UniqueConstraint("assignment_id", "sequence_no", name="uq_room_supplement_sequence"),
        Index(
            "ix_room_supplement_review",
            "room_id",
            "review_required_at",
            "id",
            sqlite_where=text("review_required_at IS NOT NULL"),
            postgresql_where=text("review_required_at IS NOT NULL"),
        ),
        CheckConstraint("sequence_no > 0", name="ck_room_supplement_sequence"),
        CheckConstraint(
            "length(body) > 0 AND length(body_digest) = 64 AND length(policy_version) = 64 "
            "AND length(policy_semantic_digest) = 64 AND length(detector_version) > 0",
            name="ck_room_supplement_proof",
        ),
        CheckConstraint(
            "(placement IN ('next_attempt','queued') AND source_run_id IS NULL AND "
            "source_input_id IS NULL) "
            "OR (placement IN ('running','held') AND source_run_id IS NOT NULL AND "
            "source_input_id IS NOT NULL)",
            name="ck_room_supplement_placement",
        ),
        CheckConstraint(
            "(placement = 'held' AND interrupt_set_digest IS NOT NULL AND "
            "length(interrupt_set_digest) = 64) "
            "OR (placement != 'held' AND interrupt_set_digest IS NULL AND "
            "branch_checkpoint_id IS NULL AND delivery_run_id IS NULL)",
            name="ck_room_supplement_held",
        ),
        CheckConstraint(
            "(dispatched_at IS NULL AND dispatched_run_id IS NULL AND "
            "dispatched_model_call_id IS NULL) OR "
            "(dispatched_at IS NOT NULL AND dispatched_run_id IS NOT NULL AND "
            "dispatched_model_call_id IS NOT NULL "
            "AND review_required_at IS NULL AND ((placement='running' AND dispatched_run_id "
            "= source_run_id) "
            "OR (placement='held' AND delivery_run_id IS NOT NULL AND dispatched_run_id = "
            "delivery_run_id)))",
            name="ck_room_supplement_dispatch",
        ),
        CheckConstraint(
            "confirmed_reply_digest IS NULL OR (dispatched_at IS NOT NULL AND "
            "length(confirmed_reply_digest) = 64)",
            name="ck_room_supplement_confirmed_reply",
        ),
        CheckConstraint(
            "review_required_at IS NULL OR placement IN ('running','held')",
            name="ck_room_supplement_review",
        ),
    )

    request_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column()
    assignment_id: Mapped[UUID] = mapped_column()
    requester_user_id: Mapped[UUID] = mapped_column()
    member_period_id: Mapped[UUID] = mapped_column()
    receipt_id: Mapped[UUID] = mapped_column()
    placement: Mapped[str] = mapped_column(String(16))
    sequence_no: Mapped[int] = mapped_column()
    body: Mapped[str] = mapped_column(Text)
    body_digest: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    policy_semantic_digest: Mapped[str] = mapped_column(String(64))
    detector_version: Mapped[str] = mapped_column(String(128))
    source_run_id: Mapped[UUID | None] = mapped_column()
    source_input_id: Mapped[UUID | None] = mapped_column()
    branch_checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    interrupt_set_digest: Mapped[str | None] = mapped_column(String(64))
    delivery_run_id: Mapped[UUID | None] = mapped_column()
    dispatched_run_id: Mapped[UUID | None] = mapped_column()
    dispatched_model_call_id: Mapped[UUID | None] = mapped_column()
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_reply_digest: Mapped[str | None] = mapped_column(String(64))
    review_required_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Most unit tests create metadata directly. Install the same source and immutability checks
# after all SQLite tables exist, so its worker tests exercise the production constraints.
_table = Base.metadata.tables[RoomSupplement.__tablename__]

for _guard in sqlite_triggers():
    event.listen(_table, "after_create", DDL(_guard).execute_if(dialect="sqlite"))
for _guard in drop_triggers(postgres=False):
    event.listen(_table, "before_drop", DDL(_guard).execute_if(dialect="sqlite"))
