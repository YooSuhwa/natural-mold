"""Private conversation identity, durable delivery and physical run provenance for Rooms."""

from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created, Timestamps
from app.models.room import _room_fk, _RoomChild


class _TaskRecord(_RoomChild):
    request_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column()


class RoomExecutionBinding(_TaskRecord, Created, Base):
    """One hidden conversation for a contiguous tenure of an assignee on a task."""

    __tablename__ = "room_execution_bindings"
    __table_args__ = (
        _room_fk("room_execution_bindings"),
        ForeignKeyConstraint(
            ["task_id", "room_id", "request_id"],
            ["room_tasks.id", "room_tasks.room_id", "room_tasks.request_id"],
            name="fk_room_binding_task",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["request_id", "requester_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_binding_requester",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["conversation_id", "org_id", "tenant_id", "requester_user_id", "conversation_source"],
            [
                "conversations.id",
                "conversations.org_id",
                "conversations.tenant_id",
                "conversations.user_id",
                "conversations.source",
            ],
            name="fk_room_binding_hidden_conversation",
            ondelete="CASCADE",
        ),
        CheckConstraint("conversation_source = 'room'", name="ck_room_binding_source"),
        CheckConstraint("generation >= 1", name="ck_room_binding_generation"),
        UniqueConstraint("task_id", "generation", name="uq_room_binding_generation"),
        UniqueConstraint("conversation_id", name="uq_room_binding_conversation"),
        UniqueConstraint("id", "conversation_id", name="uq_room_binding_id_conversation"),
        UniqueConstraint(
            "id",
            "room_id",
            "request_id",
            "task_id",
            "room_agent_id",
            "agent_id",
            name="uq_room_binding_task_agent",
        ),
    )

    # Membership may be removed and re-created for the same agent. Retain the
    # original admission identities so the worker can detect the replacement.
    room_agent_id: Mapped[UUID] = mapped_column()
    agent_id: Mapped[UUID] = mapped_column()
    requester_user_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    conversation_source: Mapped[str] = mapped_column(String(20), server_default="room")
    generation: Mapped[int] = mapped_column()


def _assignment_fk(table: str, *, with_binding: bool) -> ForeignKeyConstraint:
    columns = ["assignment_id", "room_id", "request_id", "task_id"]
    target = ["id", "room_id", "request_id", "task_id"]
    if with_binding:
        columns.append("binding_id")
        target.append("binding_id")
    suffix = "bound_assignment" if with_binding else "assignment"
    return ForeignKeyConstraint(
        columns,
        [f"room_assignments.{column}" for column in target],
        name=f"fk_{table}_{suffix}",
        ondelete="CASCADE",
    )


def _bound_conversation_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["binding_id", "conversation_id"],
        ["room_execution_bindings.id", "room_execution_bindings.conversation_id"],
        name=f"fk_{table}_conversation",
        ondelete="CASCADE",
    )


class RoomDelivery(_TaskRecord, Timestamps, Base):
    """Frozen target and idempotency key; acceptance links the exact durable inbox row."""

    __tablename__ = "room_deliveries"
    __table_args__ = (
        _room_fk("room_deliveries"),
        _assignment_fk("room_deliveries", with_binding=False),
        _assignment_fk("room_deliveries", with_binding=True),
        _bound_conversation_fk("room_deliveries"),
        ForeignKeyConstraint(
            ["input_id", "conversation_id", "delivery_key"],
            [
                "conversation_run_inputs.id",
                "conversation_run_inputs.conversation_id",
                "conversation_run_inputs.delivery_key",
            ],
            name="fk_room_delivery_input",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "(status = 'accepted' AND input_id IS NOT NULL AND binding_id IS NOT NULL"
            " AND conversation_id IS NOT NULL) OR"
            " (status IN ('pending','failed','canceled') AND input_id IS NULL"
            " AND binding_id IS NULL AND conversation_id IS NULL)",
            name="ck_room_delivery_acceptance",
        ),
        CheckConstraint("length(delivery_key) > 0", name="ck_room_delivery_key"),
        CheckConstraint(
            "input_digest IS NULL OR length(input_digest) = 64", name="ck_room_delivery_digest"
        ),
        UniqueConstraint("room_id", "delivery_key", name="uq_room_delivery_key"),
        UniqueConstraint("input_id", name="uq_room_delivery_input"),
        UniqueConstraint(
            "assignment_id", "binding_id", "input_id", name="uq_room_delivery_assignment_input"
        ),
        Index("ix_room_delivery_pending", "status", "created_at", "id"),
    )

    assignment_id: Mapped[UUID] = mapped_column()
    delivery_key: Mapped[str] = mapped_column(String(200))
    input_digest: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    binding_id: Mapped[UUID | None] = mapped_column()
    conversation_id: Mapped[UUID | None] = mapped_column()
    input_id: Mapped[UUID | None] = mapped_column()


class RoomAssignmentRun(_TaskRecord, Created, Base):
    """A physical run belongs to one attempt even when later attempts reuse its conversation."""

    __tablename__ = "room_assignment_runs"
    __table_args__ = (
        _room_fk("room_assignment_runs"),
        _assignment_fk("room_assignment_runs", with_binding=True),
        _bound_conversation_fk("room_assignment_runs"),
        ForeignKeyConstraint(
            ["run_id", "tenant_id", "org_id"],
            ["conversation_runs.id", "conversation_runs.tenant_id", "conversation_runs.org_id"],
            name="fk_room_assignment_run_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["run_id", "conversation_id"],
            ["conversation_runs.id", "conversation_runs.conversation_id"],
            name="fk_room_assignment_run_conversation",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["run_id", "conversation_id", "parent_run_id"],
            [
                "conversation_runs.id",
                "conversation_runs.conversation_id",
                "conversation_runs.parent_run_id",
            ],
            name="fk_room_assignment_resume_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "parent_run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_assignment_resume_predecessor",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["assignment_id", "binding_id", "delivery_input_id"],
            [
                "room_deliveries.assignment_id",
                "room_deliveries.binding_id",
                "room_deliveries.input_id",
            ],
            name="fk_room_assignment_run_delivery",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["input_id", "conversation_id", "run_id"],
            [
                "conversation_run_inputs.id",
                "conversation_run_inputs.conversation_id",
                "conversation_run_inputs.run_id",
            ],
            name="fk_room_assignment_run_input",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "turn_kind IN ('requester','automatic','continuation','resume')",
            name="ck_room_run_turn_kind",
        ),
        CheckConstraint("unmeasured_aux_calls >= 0", name="ck_room_run_unmeasured_calls"),
        CheckConstraint("request_run_number >= 1", name="ck_room_request_run_number"),
        CheckConstraint(
            "parent_run_id IS NULL OR run_id <> parent_run_id", name="ck_room_run_parent"
        ),
        CheckConstraint(
            "stop_code IS NULL OR stop_code = 'quota_exceeded'", name="ck_room_run_stop_code"
        ),
        CheckConstraint(
            "observed_status IS NULL OR "
            "observed_status IN ('completed','failed','interrupted','canceled','stale')",
            name="ck_room_run_observed_status",
        ),
        UniqueConstraint("request_id", "request_run_number", name="uq_room_request_run_number"),
        UniqueConstraint("run_id", name="uq_room_assignment_run"),
        UniqueConstraint("input_id", name="uq_room_assignment_run_input"),
        UniqueConstraint(
            "assignment_id", "run_id", "conversation_id", name="uq_room_assignment_run_approval"
        ),
        Index("ix_room_assignment_runs_attempt", "assignment_id", "request_run_number"),
    )

    assignment_id: Mapped[UUID] = mapped_column()
    binding_id: Mapped[UUID] = mapped_column()
    conversation_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    request_run_number: Mapped[int] = mapped_column()
    room_output_public_eligible: Mapped[bool] = mapped_column(server_default=false())
    turn_kind: Mapped[str] = mapped_column(String(16), server_default="requester")
    # Provider moderation has no token/cost receipt; retain each charge obligation.
    unmeasured_aux_calls: Mapped[int] = mapped_column(server_default="0")
    parent_run_id: Mapped[UUID | None] = mapped_column()
    input_id: Mapped[UUID] = mapped_column()
    # Only the original run consumes an accepted room delivery. Resumes have a
    # separate sealed inbox input and must reference the interrupted predecessor.
    delivery_input_id: Mapped[UUID | None] = mapped_column(
        Computed("CASE WHEN parent_run_id IS NULL THEN input_id ELSE NULL END", persisted=True)
    )
    stop_code: Mapped[str | None] = mapped_column(String(32))
    # The first terminal observer commits this marker with the assignment transition.
    observed_status: Mapped[str | None] = mapped_column(String(20))
