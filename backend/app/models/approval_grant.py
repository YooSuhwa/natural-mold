"""One decision for one call on an approval card. No argument or credential values."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Identity, Timestamps


class ApprovalGrant(Identity, Timestamps, Base):
    __tablename__ = "approval_grants"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_approval_grants"),
        UniqueConstraint("approval_request_id", "action_index", name="uq_approval_grants_action"),
        UniqueConstraint("approval_request_id", "tool_call_id", name="uq_approval_grants_call"),
        CheckConstraint("risk_tier BETWEEN 0 AND 3", name="ck_approval_grants_tier"),
        CheckConstraint(
            "status IN ('pending','approved','edited','rejected',"
            "'consumed','invalidated','expired')",
            name="ck_approval_grants_status",
        ),
        CheckConstraint(
            "(status = 'consumed') = (consumed_at IS NOT NULL)", name="ck_approval_grants_consumed"
        ),
        Index("ix_approval_grants_org_created", "org_id", "created_at"),
        Index("ix_approval_grants_run_call", "run_id", "tool_call_id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", name="fk_approval_grants_tenant_id_tenants", ondelete="CASCADE")
    )
    org_id: Mapped[UUID | None]
    approval_request_id: Mapped[UUID] = mapped_column(
        ForeignKey("approval_requests.id", name="fk_approval_grants_request", ondelete="CASCADE")
    )
    action_index: Mapped[int]
    run_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "conversation_runs.id",
            name="fk_approval_grants_run_id_conversation_runs",
            ondelete="CASCADE",
        )
    )
    tool_call_id: Mapped[str] = mapped_column(String(255))
    resource_key: Mapped[str] = mapped_column(String(120))
    call_name: Mapped[str] = mapped_column(String(128))
    args_digest: Mapped[str] = mapped_column(String(64))
    risk_tier: Mapped[int] = mapped_column(SmallInteger)
    definition_fingerprint: Mapped[str | None] = mapped_column(String(64))
    destination_fingerprint: Mapped[str | None] = mapped_column(String(64))
    connection_ref: Mapped[str | None] = mapped_column(String(80))
    connection_revision: Mapped[str | None] = mapped_column(String(64))
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    subject_user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", name="fk_approval_grants_subject_user_id_users", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    invalid_reason: Mapped[str | None] = mapped_column(String(40))
    consumed_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "conversation_runs.id", name="fk_approval_grants_consumed_run", ondelete="SET NULL"
        )
    )
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_approval_grants_decided_by_users", ondelete="SET NULL")
    )
