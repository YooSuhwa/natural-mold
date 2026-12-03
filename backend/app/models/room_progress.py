"""Body-free references to admitted requester progress frames of one owning worker."""

from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created
from app.models.room import _room_fk, _RoomChild
from app.models.room_result import room_trace_message_key


class RoomProgressSource(_RoomChild, Created, Base):
    __tablename__ = "room_progress_sources"
    __table_args__ = (
        _room_fk("room_progress_sources"),
        ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id"],
            ["room_assignments.id", "room_assignments.room_id", "room_assignments.request_id"],
            name="fk_room_progress_assignment",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["request_id", "member_period_id"],
            ["room_requests.id", "room_requests.member_period_id"],
            name="fk_room_progress_period",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_progress_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["trace_id", "conversation_id", "trace_message_key"],
            [
                "message_events.id",
                "message_events.conversation_id",
                "message_events.assistant_msg_id",
            ],
            name="fk_room_progress_trace",
            ondelete="CASCADE",
        ),
        # Link each newer revision to the same progress identity, physical run and worker fence.
        ForeignKeyConstraint(
            ["progress_id", "run_id", "owner_generation", "previous_version"],
            [
                "room_progress_sources.progress_id",
                "room_progress_sources.run_id",
                "room_progress_sources.owner_generation",
                "room_progress_sources.object_version",
            ],
            name="fk_room_progress_predecessor",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("progress_id", "object_version", name="uq_room_progress_object"),
        UniqueConstraint(
            "run_id", "owner_generation", "object_version", name="uq_room_progress_version"
        ),
        UniqueConstraint(
            "run_id", "owner_generation", "ordinal", "frame", name="uq_room_progress_frame"
        ),
        UniqueConstraint(
            "progress_id",
            "run_id",
            "owner_generation",
            "object_version",
            name="uq_room_progress_predecessor",
        ),
        CheckConstraint(
            "ordinal > 0 AND frame >= 0 AND object_version > 0 AND owner_generation >= 0",
            name="ck_room_progress_position",
        ),
        CheckConstraint(
            "replace(trace_message_key, '-', '') = replace(CAST(run_id AS VARCHAR(36)), '-', '')",
            name="ck_room_progress_trace_run",
        ),
        CheckConstraint(
            "length(source_policy_version) > 0 AND length(policy_version) > 0 AND "
            "length(policy_semantic_digest) = 64 AND length(detector_version) > 0",
            name="ck_room_progress_policy",
        ),
        CheckConstraint(
            "length(prefix_digest) = 64 AND length(digest_version) > 15 "
            "AND digest_version LIKE 'tenant-hmac-v1:%'",
            name="ck_room_progress_digest",
        ),
    )

    progress_id: Mapped[UUID] = mapped_column()
    assignment_id: Mapped[UUID] = mapped_column()
    request_id: Mapped[UUID] = mapped_column()
    member_period_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    trace_id: Mapped[UUID] = mapped_column()
    trace_message_key: Mapped[str] = mapped_column(String(64), default=room_trace_message_key)
    owner_generation: Mapped[int] = mapped_column()
    ordinal: Mapped[int] = mapped_column(BigInteger)
    frame: Mapped[int] = mapped_column()
    object_version: Mapped[int] = mapped_column()
    previous_version: Mapped[int | None] = mapped_column(
        Computed("CASE WHEN object_version > 1 THEN object_version - 1 END", persisted=True)
    )
    source_policy_version: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    policy_semantic_digest: Mapped[str] = mapped_column(String(64))
    detector_version: Mapped[str] = mapped_column(String(128))
    digest_version: Mapped[str] = mapped_column(String(80))
    prefix_digest: Mapped[str] = mapped_column(String(64))
