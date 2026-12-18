"""Approval requests (feature plan v2 순번 13, chapter 17.2; ``app/approvals``).

One row per approval interrupt of a run: the run stopped before a tool that needs a
person's decision, and this row is that decision, wherever it is made (the chat's
approval card or the approval inbox). ``status`` moves away from ``pending`` exactly once
(compare-and-set in ``app.approvals.service.claim``), in the same transaction that queues
the resumed run, so two deciders can never resume a run twice.

What is kept: who ran it and who decides, the run and interrupt it belongs to, the
actions as the decider sees them (credential values already masked), the hash of the
original arguments (rechecked against the checkpoint right before the resume), the
policy version the run was pinned to and when it expires. Company rows (RLS
``DIRECT_TENANT``) that cascade with the company, the conversation and the run.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Identity, Timestamps

APPROVAL_STATUSES: Final = ("pending", "approved", "edited", "rejected", "expired", "canceled")
APPROVAL_SOURCES: Final = (
    "chat",
    "trigger",
    "api",
    "subagent",
    "workflow",
    "registration",
    "room",
    "skill_intake",
)
APPROVAL_KINDS: Final = ("tool", "business", "registration", "skill_intake_review")
APPROVAL_CHANNELS: Final = ("chat", "inbox", "expiry", "emergency_stop")
_TABLE = "approval_requests"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ",".join(f"'{value}'" for value in values) + ")"


STATUS_CHECK: Final = _in("status", APPROVAL_STATUSES)
SOURCE_CHECK: Final = _in("source", APPROVAL_SOURCES)
CHANNEL_CHECK: Final = "channel IS NULL OR " + _in("channel", APPROVAL_CHANNELS)
KIND_CHECK: Final = _in("kind", APPROVAL_KINDS)
SHAPE_CHECK: Final = (
    "(kind = 'tool' AND conversation_id IS NOT NULL AND run_id IS NOT NULL) OR "
    "(kind = 'business' AND workflow_step_run_id IS NOT NULL)"
    " OR (kind='skill_intake_review' AND source='skill_intake' AND resource_id IS NOT NULL "
    "AND org_id IS NOT NULL AND run_id IS NULL)"
    " OR (kind = 'registration' AND resource_type IS NOT NULL AND resource_id IS NOT NULL)"
)


class ApprovalRequest(Identity, Timestamps, Base):
    __tablename__ = _TABLE
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_approval_requests"),
        UniqueConstraint("run_id", "interrupt_id", name="uq_approval_requests_run_interrupt"),
        CheckConstraint(
            "(room_assignment_id IS NULL AND source != 'room' AND room_resume_encrypted IS NULL)"
            " OR (room_assignment_id IS NOT NULL AND kind = 'tool' AND source = 'room'"
            " AND org_id IS NOT NULL AND trigger_id IS NULL AND trigger_run_id IS NULL"
            " AND api_run_id IS NULL AND workflow_run_id IS NULL AND workflow_step_run_id IS NULL"
            " AND resource_type IS NULL AND resource_id IS NULL)",
            name="ck_approval_request_room_shape",
        ),
        ForeignKeyConstraint(
            ["room_assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_approval_room_assignment_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_assignment_id", "org_id", "tenant_id"],
            ["room_assignments.id", "room_assignments.org_id", "room_assignments.tenant_id"],
            name="fk_approval_room_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_assignment_id", "resumed_run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_approval_room_resumed_run",
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("ix_approval_room_assignment", "room_assignment_id"),
        CheckConstraint(STATUS_CHECK, name="ck_approval_requests_status"),
        CheckConstraint(SOURCE_CHECK, name="ck_approval_requests_source"),
        CheckConstraint(CHANNEL_CHECK, name="ck_approval_requests_channel"),
        CheckConstraint(KIND_CHECK, name="ck_approval_requests_kind"),
        CheckConstraint(SHAPE_CHECK, name="ck_approval_requests_shape"),
        Index("ix_approval_requests_decider_status", "decider_user_id", "status"),
        Index("ix_approval_requests_status_expires", "status", "expires_at"),
        Index("ix_approval_requests_conversation", "conversation_id"),
        Index("ix_approval_requests_resource", "resource_type", "resource_id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE", name="fk_approval_requests_tenant_id_tenants")
    )
    org_id: Mapped[UUID | None] = mapped_column(nullable=True)
    conversation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "conversations.id",
            ondelete="CASCADE",
            name="fk_approval_requests_conversation_id_conversations",
        )
    )
    run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "conversation_runs.id",
            ondelete="CASCADE",
            name="fk_approval_requests_run_id_conversation_runs",
        )
    )
    room_assignment_id: Mapped[UUID | None] = mapped_column()
    room_resume_encrypted: Mapped[str | None] = mapped_column(Text)
    interrupt_id: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="tool", server_default="tool")
    workflow_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "workflow_runs.id",
            ondelete="CASCADE",
            name="fk_approval_requests_workflow_run_id_workflow_runs",
        )
    )
    workflow_step_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "workflow_step_runs.id",
            ondelete="CASCADE",
            name="fk_approval_requests_workflow_step_run_id_workflow_step_runs",
        )
    )
    namespace: Mapped[list[str]] = mapped_column(JSON, default=list)
    agent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL", name="fk_approval_requests_agent_id_agents")
    )
    agent_name: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(20))
    trigger_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "agent_triggers.id",
            ondelete="SET NULL",
            name="fk_approval_requests_trigger_id_agent_triggers",
        )
    )
    trigger_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "agent_trigger_runs.id",
            ondelete="SET NULL",
            name="fk_approval_requests_trigger_run_id_agent_trigger_runs",
        )
    )
    api_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "agent_api_runs.id",
            ondelete="SET NULL",
            name="fk_approval_requests_api_run_id_agent_api_runs",
        )
    )
    resource_type: Mapped[str | None] = mapped_column(String(40))
    resource_id: Mapped[UUID | None] = mapped_column()
    skill_intake_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("skill_intakes.id", ondelete="CASCADE")
    )
    subject_user_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id", ondelete="CASCADE", name="fk_approval_requests_subject_user_id_users"
        )
    )
    requester_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", ondelete="SET NULL", name="fk_approval_requests_requester_user_id_users"
        )
    )
    decider_user_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id", ondelete="CASCADE", name="fk_approval_requests_decider_user_id_users"
        )
    )
    decided_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="fk_approval_requests_decided_by_users")
    )
    actions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    args_digest: Mapped[str] = mapped_column(String(64))
    edited_args_digest: Mapped[str | None] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    policy_version: Mapped[int | None] = mapped_column(Integer)
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    channel: Mapped[str | None] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(200))
    decision_no: Mapped[int] = mapped_column(Integer, default=0)
    decisions: Mapped[list[str] | None] = mapped_column(JSON)
    resumed_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "conversation_runs.id",
            ondelete="SET NULL",
            name="fk_approval_requests_resumed_run_id_conversation_runs",
        )
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expiring_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
