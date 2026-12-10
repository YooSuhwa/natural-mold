"""Checked file objects, requester-only results and immutable published versions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created, Identity, org_fk
from app.models.resource_scope import RequiredOrgScope
from app.models.room import _room_fk, _RoomChild


class RoomFileObject(Identity, Created, RequiredOrgScope, Base):
    """A deletion lease survives removal of the room or the logical file."""

    __tablename__ = "room_file_objects"
    __table_args__ = (
        org_fk("room_file_objects", ondelete="CASCADE"),
        UniqueConstraint("room_id", "org_id", "tenant_id", "id", name="uq_room_file_object_scope"),
        Index("ix_room_file_object_cleanup", "tenant_id", "cleanup_after"),
    )

    room_id: Mapped[UUID] = mapped_column()
    cleanup_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def _object_fk(name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["room_id", "org_id", "tenant_id", "object_id"],
        [
            "room_file_objects.room_id",
            "room_file_objects.org_id",
            "room_file_objects.tenant_id",
            "room_file_objects.id",
        ],
        name=f"fk_{name}_object",
    )


class RoomFileCandidate(_RoomChild, Created, Base):
    __tablename__ = "room_file_candidates"
    __table_args__ = (
        _room_fk("room_file_candidates"),
        _object_fk("room_file_candidate"),
        ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_file_candidate_work",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_file_candidate_run",
            ondelete="CASCADE",
        ),
        UniqueConstraint("room_id", "file_id", "version", name="uq_room_file_candidate_version"),
        UniqueConstraint("object_id", name="uq_room_file_candidate_object"),
        UniqueConstraint("result_id", name="uq_room_file_candidate_result"),
        CheckConstraint(
            "version >= 1 AND byte_size >= 0 AND length(sha256) = 64",
            name="ck_room_file_candidate_shape",
        ),
        Index("ix_room_file_candidate_owner", "assignment_id", "requester_id", "member_period_id"),
    )

    file_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column()
    assignment_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column()
    result_id: Mapped[UUID | None] = mapped_column()
    request_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    member_period_id: Mapped[UUID] = mapped_column()
    requester_id: Mapped[UUID] = mapped_column()
    object_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(255))
    byte_size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    detector_version: Mapped[str] = mapped_column(String(128))
    policy_semantics: Mapped[str] = mapped_column(String(64))


class RoomFilePublication(_RoomChild, Created, Base):
    """The source fields are historical approval evidence, independent of source retention."""

    __tablename__ = "room_file_publications"
    __table_args__ = (
        _room_fk("room_file_publications"),
        _object_fk("room_file_publication"),
        ForeignKeyConstraint(
            ["room_id", "id"],
            ["room_file_versions.room_id", "room_file_versions.id"],
            name="fk_room_file_publication_version",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_id", "receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_file_publish_receipt",
            ondelete="CASCADE",
        ),
        UniqueConstraint("receipt_id", name="uq_room_file_publish_receipt"),
        UniqueConstraint("object_id", name="uq_room_file_published_object"),
        UniqueConstraint("room_id", "source_candidate_id", name="uq_room_published_candidate"),
        CheckConstraint("length(sha256) = 64", name="ck_room_file_publication_hash"),
        CheckConstraint(
            "(source_candidate_id IS NULL) = (source_assignment_id IS NULL)",
            name="ck_room_file_publication_source",
        ),
    )

    object_id: Mapped[UUID] = mapped_column()
    receipt_id: Mapped[UUID] = mapped_column()
    approved_by: Mapped[UUID] = mapped_column()
    source_candidate_id: Mapped[UUID | None] = mapped_column()
    source_assignment_id: Mapped[UUID | None] = mapped_column()
    sha256: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    detector_version: Mapped[str] = mapped_column(String(128))
    policy_semantics: Mapped[str] = mapped_column(String(64))


class RoomMessageFile(_RoomChild, Created, Base):
    __tablename__ = "room_message_files"
    __table_args__ = (
        _room_fk("room_message_files"),
        ForeignKeyConstraint(
            ["room_id", "message_id", "message_version"],
            [
                "room_message_versions.room_id",
                "room_message_versions.message_id",
                "room_message_versions.version",
            ],
            name="fk_room_message_file_revision",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_id", "file_version_id"],
            ["room_file_versions.room_id", "room_file_versions.id"],
            name="fk_room_message_file_version",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "room_id",
            "message_id",
            "message_version",
            "file_version_id",
            name="uq_room_message_file",
        ),
    )

    message_id: Mapped[UUID] = mapped_column()
    message_version: Mapped[int] = mapped_column()
    file_version_id: Mapped[UUID] = mapped_column()


class RoomMessageFileOutput(_RoomChild, Created, Base):
    __tablename__ = "room_message_file_outputs"
    __table_args__ = (
        _room_fk("room_message_file_outputs"),
        ForeignKeyConstraint(
            ["room_id", "message_id", "message_version"],
            [
                "room_message_versions.room_id",
                "room_message_versions.message_id",
                "room_message_versions.version",
            ],
            name="fk_room_file_output_revision",
            ondelete="CASCADE",
        ),
        UniqueConstraint("room_id", "message_id", "message_version", name="uq_room_file_output"),
        CheckConstraint(
            "result_file_format IN ('text','markdown')", name="ck_room_file_output_format"
        ),
    )

    message_id: Mapped[UUID] = mapped_column()
    message_version: Mapped[int] = mapped_column()
    result_file_format: Mapped[str] = mapped_column(String(12))
