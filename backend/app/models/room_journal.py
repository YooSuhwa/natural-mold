"""Versioned room content and the ordered, body-free journal used to project it."""

from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created
from app.models.room import _room_fk, _RoomChild


class RoomCommandReceipt(_RoomChild, Created, Base):
    __tablename__ = "room_command_receipts"
    __table_args__ = (
        _room_fk("room_command_receipts"),
        UniqueConstraint(
            "room_id", "actor_user_id", "command_id", name="uq_room_command_receipt_key"
        ),
        UniqueConstraint("room_id", "id", name="uq_room_command_receipt_scope"),
        CheckConstraint(
            "length(request_digest) = 64 AND digest_version LIKE 'tenant-hmac-v1:%' "
            "AND length(digest_version) > 15",
            name="ck_room_command_digest",
        ),
    )

    actor_user_id: Mapped[UUID] = mapped_column()
    member_period_id: Mapped[UUID | None] = mapped_column()
    command_id: Mapped[UUID] = mapped_column()
    operation: Mapped[str] = mapped_column(String(40))
    result: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True))
    digest_version: Mapped[str] = mapped_column(String(80))
    request_digest: Mapped[str] = mapped_column(String(64))


class RoomMessageVersion(_RoomChild, Created, Base):
    __tablename__ = "room_message_versions"
    __table_args__ = (
        _room_fk("room_message_versions"),
        ForeignKeyConstraint(
            ["message_id", "room_id"],
            ["room_messages.id", "room_messages.room_id"],
            name="fk_room_version_message",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_id", "receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_version_receipt",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("room_id", "message_id", "version", name="uq_room_version_message"),
        UniqueConstraint("receipt_id", name="uq_room_version_receipt"),
        CheckConstraint(
            "moderation_reason IS NULL OR (state = 'hidden' AND "
            "moderation_reason IN ('personal_data','inappropriate','other'))",
            name="ck_room_version_moderation",
        ),
        CheckConstraint("version >= 1", name="ck_room_version_number"),
        CheckConstraint(
            "(state IN ('posted','edited') AND body IS NOT NULL) OR "
            "(state IN ('deleted','hidden') AND body IS NULL)",
            name="ck_room_version_body",
        ),
        CheckConstraint("state != 'posted' OR version = 1", name="ck_room_version_first"),
        CheckConstraint(
            "receipt_id IS NOT NULL OR (state = 'posted' AND version = 1)",
            name="ck_room_version_receipt",
        ),
    )

    message_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column()
    receipt_id: Mapped[UUID | None] = mapped_column()
    state: Mapped[str] = mapped_column(String(16))
    moderation_reason: Mapped[str | None] = mapped_column(String(24))
    body: Mapped[str | None] = mapped_column(Text)
    body_digest: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str | None] = mapped_column(String(64))
    policy_semantic_digest: Mapped[str | None] = mapped_column(String(64))
    detector_version: Mapped[str | None] = mapped_column(String(128))
    mentioned_user_ids: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    target_agent_ids: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")


class RoomEvent(_RoomChild, Created, Base):
    __tablename__ = "room_events"
    __table_args__ = (
        _room_fk("room_events"),
        UniqueConstraint("room_id", "seq", name="uq_room_event_seq"),
        UniqueConstraint(
            "room_id", "origin_kind", "origin_id", "ordinal", "frame", name="uq_room_event_origin"
        ),
        ForeignKeyConstraint(
            ["room_id", "message_id", "message_version"],
            [
                "room_message_versions.room_id",
                "room_message_versions.message_id",
                "room_message_versions.version",
            ],
            name="fk_room_event_version",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["request_id", "room_id"],
            ["room_requests.id", "room_requests.room_id"],
            name="fk_room_event_request",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id"],
            ["room_assignments.id", "room_assignments.room_id", "room_assignments.request_id"],
            name="fk_room_event_assignment",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("seq > 0 AND ordinal >= 0 AND frame >= 0", name="ck_room_event_position"),
        CheckConstraint(
            "(message_id IS NULL) = (message_version IS NULL)", name="ck_room_event_version"
        ),
        CheckConstraint(
            "assignment_id IS NULL OR request_id IS NOT NULL", name="ck_room_event_root"
        ),
        CheckConstraint(
            "(audience = 'room' AND recipient_user_id IS NULL) OR "
            "(audience = 'requester' AND recipient_user_id IS NOT NULL)",
            name="ck_room_event_audience",
        ),
        CheckConstraint(
            "object_version > 0 AND (attempt_no IS NULL OR attempt_no > 0)",
            name="ck_room_event_object_version",
        ),
        CheckConstraint(
            "wait_reason IS NULL OR audience = 'requester'", name="ck_room_event_private_reason"
        ),
        Index("ix_room_event_message_seq", "room_id", "message_id", "seq"),
        Index("ix_room_event_origin_seq", "room_id", "origin_id", "seq"),
        Index("ix_room_event_assignment", "room_id", "assignment_id", "seq"),
    )

    object_version: Mapped[int] = mapped_column()
    status: Mapped[str | None] = mapped_column(String(24))
    wait_reason: Mapped[str | None] = mapped_column(String(40))
    attempt_no: Mapped[int | None] = mapped_column()
    is_current: Mapped[bool | None] = mapped_column()
    seq: Mapped[int] = mapped_column(BigInteger)
    origin_kind: Mapped[str] = mapped_column(String(40))
    origin_id: Mapped[UUID] = mapped_column()
    ordinal: Mapped[int] = mapped_column(BigInteger)
    frame: Mapped[int] = mapped_column()
    kind: Mapped[str] = mapped_column(String(48))
    audience: Mapped[str] = mapped_column(String(16))
    recipient_user_id: Mapped[UUID | None] = mapped_column()
    message_id: Mapped[UUID | None] = mapped_column()
    message_version: Mapped[int | None] = mapped_column()
    request_id: Mapped[UUID | None] = mapped_column()
    assignment_id: Mapped[UUID | None] = mapped_column()
    policy_version: Mapped[str] = mapped_column(String(64))
