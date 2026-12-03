"""Shared room messages, request budgets, target tasks and assignment attempts."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Timestamps
from app.models.room import _room_fk, _RoomChild

_ACTIVE_OR_CLEANUP = (
    "is_current AND (status IN ('queued','running','waiting') OR hold_reason = 'stop_cleanup')"
)


class RoomMessage(_RoomChild, Timestamps, Base):
    """A room-visible post. Admission signs the sanitized text and frozen recipients."""

    __tablename__ = "room_messages"
    __table_args__ = (
        _room_fk("room_messages"),
        CheckConstraint(
            "policy_semantic_digest IS NULL OR length(policy_semantic_digest) = 64",
            name="ck_room_message_policy_semantics",
        ),
        UniqueConstraint("id", "room_id", name="uq_room_messages_room"),
        UniqueConstraint("id", "room_id", "author_user_id", name="uq_room_message_actor"),
        UniqueConstraint(
            "room_id", "author_user_id", "client_request_id", name="uq_room_message_key"
        ),
        Index("ix_room_message_thread", "room_id", "thread_id", "created_at", "id"),
    )

    thread_id: Mapped[UUID] = mapped_column()
    # Identity snapshots survive account purge; execution revalidates live membership.
    author_user_id: Mapped[UUID] = mapped_column()
    member_period_id: Mapped[UUID | None] = mapped_column()
    client_request_id: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    target_agent_ids: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    body_digest: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str | None] = mapped_column(String(64))
    # Distinguish changes in detector policy from unrelated tenant edits on explicit retry.
    policy_semantic_digest: Mapped[str | None] = mapped_column(String(64))
    detector_version: Mapped[str | None] = mapped_column(String(128))


class RoomRequest(_RoomChild, Timestamps, Base):
    """Budget shared by all target tasks of this accepted human request."""

    __tablename__ = "room_requests"
    __table_args__ = (
        _room_fk("room_requests"),
        ForeignKeyConstraint(
            ["message_id", "room_id", "requester_user_id"],
            ["room_messages.id", "room_messages.room_id", "room_messages.author_user_id"],
            name="fk_room_request_message",
            ondelete="CASCADE",
        ),
        UniqueConstraint("message_id", name="uq_room_request_message"),
        UniqueConstraint("id", "room_id", name="uq_room_request_room"),
        UniqueConstraint("id", "requester_user_id", name="uq_room_request_requester"),
        CheckConstraint(
            "auto_run_streak >= 0 AND run_count >= 0 AND "
            "(max_assignments IS NULL OR max_assignments >= 0) "
            "AND (max_runs IS NULL OR max_runs >= 0) "
            "AND (max_concurrent IS NULL OR max_concurrent >= 0) "
            "AND (max_auto_streak IS NULL OR max_auto_streak >= 0) "
            "AND (max_cost_usd IS NULL OR max_cost_usd >= 0)",
            name="ck_room_request_limits",
        ),
        CheckConstraint(
            "retained_priced_usd >= 0 AND retained_tokens >= 0 AND retained_unpriced_count >= 0 "
            "AND retained_pending_count >= 0",
            name="ck_room_request_retained",
        ),
        Index("ix_room_request_requester", "room_id", "requester_user_id", "created_at"),
    )

    message_id: Mapped[UUID] = mapped_column()
    requester_user_id: Mapped[UUID] = mapped_column()
    member_period_id: Mapped[UUID] = mapped_column()
    initial_input_consumed: Mapped[bool] = mapped_column(Boolean, server_default=false())
    auto_run_streak: Mapped[int] = mapped_column(server_default="0")
    # Monotonic while the request survives, including physical run retention.
    run_count: Mapped[int] = mapped_column(server_default="0")
    # Aggregate rows removed by physical run retention under this request's lock.
    retained_priced_usd: Mapped[Decimal] = mapped_column(Numeric(24, 6), server_default="0")
    retained_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    retained_unpriced_count: Mapped[int] = mapped_column(BigInteger, server_default="0")
    retained_pending_count: Mapped[int] = mapped_column(BigInteger, server_default="0")
    max_assignments: Mapped[int | None] = mapped_column()
    max_runs: Mapped[int | None] = mapped_column()
    max_concurrent: Mapped[int | None] = mapped_column()
    max_auto_streak: Mapped[int | None] = mapped_column()
    max_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RoomTask(_RoomChild, Timestamps, Base):
    """One independent unit of work for a target selected by the originating request."""

    __tablename__ = "room_tasks"
    __table_args__ = (
        _room_fk("room_tasks"),
        ForeignKeyConstraint(
            ["request_id", "room_id"],
            ["room_requests.id", "room_requests.room_id"],
            name="fk_room_task_request",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "room_id", "request_id", name="uq_room_task_request"),
        UniqueConstraint("request_id", "initial_room_agent_id", name="uq_room_task_target"),
    )

    request_id: Mapped[UUID] = mapped_column()
    initial_room_agent_id: Mapped[UUID | None] = mapped_column()


class RoomAssignment(_RoomChild, Timestamps, Base):
    """One historical attempt; restarting or reassigning creates a new sequence number."""

    __tablename__ = "room_assignments"
    __table_args__ = (
        _room_fk("room_assignments"),
        ForeignKeyConstraint(
            ["task_id", "room_id", "request_id"],
            ["room_tasks.id", "room_tasks.room_id", "room_tasks.request_id"],
            name="fk_room_assignment_task",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["binding_id", "room_id", "request_id", "task_id", "room_agent_id", "agent_id"],
            [
                "room_execution_bindings.id",
                "room_execution_bindings.room_id",
                "room_execution_bindings.request_id",
                "room_execution_bindings.task_id",
                "room_execution_bindings.room_agent_id",
                "room_execution_bindings.agent_id",
            ],
            name="fk_room_assignment_binding_scope",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("id", "org_id", "tenant_id", name="uq_room_assignment_scope"),
        UniqueConstraint("task_id", "attempt_no", name="uq_room_assignment_attempt"),
        UniqueConstraint("id", "room_id", "request_id", name="uq_room_assignment_request"),
        UniqueConstraint("id", "room_id", "request_id", "task_id", name="uq_room_assignment_task"),
        UniqueConstraint(
            "id",
            "room_id",
            "request_id",
            "task_id",
            "binding_id",
            name="uq_room_assignment_binding",
        ),
        Index(
            "uq_room_assignment_current",
            "task_id",
            unique=True,
            postgresql_where=text("is_current"),
            sqlite_where=text("is_current"),
        ),
        Index(
            "uq_room_assignment_slot",
            "room_id",
            "agent_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
            sqlite_where=text("status = 'running'"),
        ),
        Index(
            "ix_room_assignment_queue",
            "room_id",
            "agent_id",
            "status",
            text("queue_priority DESC"),
            "queued_at",
            "id",
        ),
        Index("ix_room_assignment_sweep", "org_id", "status", "id"),
        CheckConstraint("room_work_generation >= 0", name="ck_room_assignment_generation"),
        CheckConstraint("attempt_no >= 1", name="ck_room_assignment_attempt"),
        CheckConstraint(
            "identity_mode IN ('fixed','per_user')", name="ck_room_assignment_identity"
        ),
        Index(
            "ix_room_assignment_lifecycle",
            "id",
            postgresql_where=text(_ACTIVE_OR_CLEANUP),
            sqlite_where=text(_ACTIVE_OR_CLEANUP),
        ),
        CheckConstraint(
            "status IN ('queued','running','waiting','completed','failed','canceled','rejected')",
            name="ck_room_assignment_status",
        ),
        CheckConstraint("status != 'running' OR is_current", name="ck_room_assignment_active"),
    )

    request_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column()
    room_work_generation: Mapped[int] = mapped_column(server_default="0")
    # Invitations may be removed and recreated. A new invitation cannot take over this attempt.
    room_agent_id: Mapped[UUID] = mapped_column()
    agent_id: Mapped[UUID] = mapped_column()
    identity_mode: Mapped[str] = mapped_column(String(16))
    credential_subject_user_id: Mapped[UUID] = mapped_column()
    attempt_no: Mapped[int] = mapped_column()
    is_current: Mapped[bool] = mapped_column(Boolean, server_default=true())
    binding_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "room_execution_bindings.id", ondelete="SET NULL", name="fk_room_assignment_binding"
        )
    )
    status: Mapped[str] = mapped_column(String(24), server_default="queued")
    wait_reason: Mapped[str | None] = mapped_column(String(40))
    hold_reason: Mapped[str | None] = mapped_column(String(40))
    outcome: Mapped[str | None] = mapped_column(String(64))
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    queue_priority: Mapped[int] = mapped_column(server_default="0")
    policy_version: Mapped[int | None] = mapped_column()
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    force_new_conversation: Mapped[bool] = mapped_column(Boolean, server_default=false())
