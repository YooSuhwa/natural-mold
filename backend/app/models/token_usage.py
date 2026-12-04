from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.resource_scope import NullableOrgScope, resource_scope_constraints


def _user_fk() -> ForeignKey:
    return ForeignKey("users.id", ondelete="SET NULL")


class TokenUsage(NullableOrgScope, Base):
    __tablename__ = "token_usages"
    __table_args__ = (
        *resource_scope_constraints("token_usages", system=False),
        CheckConstraint(
            "(room_id IS NULL AND room_request_id IS NULL AND room_assignment_id IS NULL) OR "
            "(room_id IS NOT NULL AND room_request_id IS NOT NULL "
            "AND org_id IS NOT NULL AND tenant_id IS NOT NULL)",
            name="ck_token_usage_room_shape",
        ),
        ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_token_usage_room_scope",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["room_request_id", "room_id"],
            ["room_requests.id", "room_requests.room_id"],
            name="fk_token_usage_room_request",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["room_assignment_id", "room_id", "room_request_id"],
            ["room_assignments.id", "room_assignments.room_id", "room_assignments.request_id"],
            name="fk_token_usage_room_assignment",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["room_assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_token_usage_room_run",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["room_assignment_id", "auxiliary_run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_token_usage_room_aux",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["room_request_id", "caller_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_token_usage_room_caller",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "room_assignment_id IS NULL OR (conversation_id IS NOT NULL AND "
            "((run_id IS NULL AND auxiliary_run_id IS NOT NULL) OR "
            "(run_id IS NOT NULL AND auxiliary_run_id IS NULL)))",
            name="ck_token_usage_room_physical",
        ),
        Index("ix_token_usage_room_request", "room_id", "room_request_id"),
        Index("ix_token_usage_room_assignment", "room_assignment_id"),
        Index("ix_token_usages_org_created", "org_id", "created_at"),
        Index("ix_token_usages_agent_caller", "agent_id", "caller_user_id"),
        CheckConstraint(
            "llm_credential_scope IS NULL OR llm_credential_scope IN ('personal','tenant')",
            name="ck_token_usages_llm_credential_scope",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    room_id: Mapped[uuid.UUID | None] = mapped_column()
    room_request_id: Mapped[uuid.UUID | None] = mapped_column()
    room_assignment_id: Mapped[uuid.UUID | None] = mapped_column()
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="CASCADE"),
        nullable=True,
        unique=True,
    )
    # Multiple auxiliary model calls can contribute separate measured postings to one chat run.
    auxiliary_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # NULL: a background job's model call (memory consolidation, ``invoker_type='job'``).
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    # F-14 (11.10): copied from the run at write time (``tenancy.attribution``).
    caller_user_id: Mapped[uuid.UUID | None] = mapped_column(_user_fk(), nullable=True)
    resource_owner_user_id: Mapped[uuid.UUID | None] = mapped_column(_user_fk(), nullable=True)
    on_behalf_of_user_id: Mapped[uuid.UUID | None] = mapped_column(_user_fk(), nullable=True)
    credential_subject_user_id: Mapped[uuid.UUID | None] = mapped_column(_user_fk(), nullable=True)
    run_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # "personal" (a user's own key) or "tenant" (a company shared key); NULL: keyless/older.
    llm_credential_scope: Mapped[str | None] = mapped_column(String(20), nullable=True)
    invoker_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
