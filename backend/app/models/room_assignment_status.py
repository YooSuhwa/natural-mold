"""Committed source snapshots pending projection into a room journal."""

from uuid import UUID

from sqlalchemy import DDL, BigInteger, Boolean, CheckConstraint, Index, Integer, String, event
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.migrations import room_status_source, room_wait_event_source
from app.models.approval_request import ApprovalRequest
from app.models.resource_scope import RequiredOrgScope
from app.models.room_work import RoomAssignment
from app.models.room_work_wait import RoomQuestionWait


class RoomAssignmentStatusOutbox(RequiredOrgScope, Base):
    __tablename__ = room_status_source.TABLE
    __table_args__ = (
        CheckConstraint("attempt_no > 0", name="ck_room_status_source_attempt"),
        CheckConstraint(
            "(origin_kind='assignment' AND origin_id=assignment_id AND recipient_user_id IS NULL)"
            " OR (origin_kind IN ('approval','wait') AND recipient_user_id IS NOT NULL)",
            name="ck_room_status_source_kind",
        ),
        Index("ix_room_status_source_room", "room_id", "seq"),
        {"sqlite_autoincrement": True},
    )
    # An FK to a Room would take a key-share lock while the worker holds a run lock.
    # Scope comes from the trigger's source. Room deletion explicitly cleans the outbox.
    seq: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    room_id: Mapped[UUID] = mapped_column()
    request_id: Mapped[UUID] = mapped_column()
    assignment_id: Mapped[UUID] = mapped_column()
    attempt_no: Mapped[int] = mapped_column()
    is_current: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(24))
    wait_reason: Mapped[str | None] = mapped_column(String(40))
    origin_kind: Mapped[str] = mapped_column(String(16))
    origin_id: Mapped[UUID] = mapped_column()
    object_version: Mapped[int | None] = mapped_column()
    recipient_user_id: Mapped[UUID | None] = mapped_column()
    coarse_changed: Mapped[bool] = mapped_column(Boolean)


# In-memory test databases use metadata.create_all, while PostgreSQL uses Alembic.
_outbox = Base.metadata.tables[RoomAssignmentStatusOutbox.__tablename__]
for _source in (RoomAssignment, RoomQuestionWait, ApprovalRequest):
    _outbox.add_is_dependent_on(Base.metadata.tables[_source.__tablename__])
for _module in (room_status_source, room_wait_event_source):
    for _sql in _module.sqlite_trigger_sql():
        event.listen(_outbox, "after_create", DDL(_sql).execute_if(dialect="sqlite"))
    for _sql in _module.drop_sqlite_trigger_sql():
        event.listen(_outbox, "before_drop", DDL(_sql).execute_if(dialect="sqlite"))
