"""Owner-scoped addresses and references. Runtime and approval records stay authoritative."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Identity, Timestamps, org_fk
from app.models.resource_scope import RequiredOrgScope

OWNER = ("tenant_id", "org_id", "user_id")


class Owned(RequiredOrgScope, Identity, Timestamps):
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))


def owned_fk(table: str, key: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        [*OWNER, key], [f"{table}.{column}" for column in (*OWNER, "id")], ondelete="CASCADE"
    )


def owner_key() -> UniqueConstraint:
    return UniqueConstraint(*OWNER, "id")


def active_index(name: str, *keys: str, condition: str) -> Index:
    return Index(
        name, *keys, unique=True, postgresql_where=text(condition), sqlite_where=text(condition)
    )


class MoldyProfile(Owned, Base):
    __tablename__ = "moldy_profiles"
    __table_args__ = (
        org_fk(__tablename__, "CASCADE"),
        UniqueConstraint(*OWNER),
        owner_key(),
        ForeignKeyConstraint(
            ["agent_id", "org_id", "tenant_id"],
            ["agents.id", "agents.org_id", "agents.tenant_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("main_generation >= 0 AND revision > 0"),
        CheckConstraint("is_moldy_managed", name="ck_moldy_profile_marker"),
        ForeignKeyConstraint(
            ["agent_id", "org_id", "tenant_id", "user_id", "is_moldy_managed"],
            [
                "agents.id",
                "agents.org_id",
                "agents.tenant_id",
                "agents.user_id",
                "agents.is_moldy_managed",
            ],
            name="fk_moldy_managed_owner",
            ondelete="RESTRICT",
        ),
    )
    is_moldy_managed: Mapped[bool] = mapped_column(default=True, server_default=true())
    agent_id: Mapped[UUID] = mapped_column(unique=True)
    main_conversation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="RESTRICT"), unique=True
    )
    main_generation: Mapped[int] = mapped_column(default=0, server_default="0")
    provision_state: Mapped[str] = mapped_column(default="ready")
    bundle_version: Mapped[str | None]
    revision: Mapped[int] = mapped_column(default=1)
    settings_ref: Mapped[UUID | None]


class MoldyContext(Owned, Base):
    __tablename__ = "moldy_contexts"
    __table_args__ = (
        owned_fk("moldy_profiles", "profile_id"),
        owner_key(),
        UniqueConstraint("profile_id", "main_generation", "context_revision"),
        active_index(
            "uq_moldy_active_main",
            "profile_id",
            "main_generation",
            condition="active AND purpose = 'main'",
        ),
        CheckConstraint("main_generation >= 0 AND context_revision > 0"),
        CheckConstraint("purpose IN ('main','work','goal')"),
    )
    profile_id: Mapped[UUID]
    main_conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    execution_conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), unique=True
    )
    main_generation: Mapped[int]
    context_revision: Mapped[int]
    checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    branch_id: Mapped[str | None]
    active: Mapped[bool] = mapped_column(default=True)
    purpose: Mapped[str] = mapped_column(default="main")


class MoldyRequest(Owned, Base):
    __tablename__ = "moldy_requests"
    __table_args__ = (
        org_fk(__tablename__, "CASCADE"),
        UniqueConstraint(*OWNER, "operation", "request_id"),
    )
    operation: Mapped[str]
    request_id: Mapped[UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    target_id: Mapped[UUID]
    main_generation: Mapped[int | None]
    execution_request_id: Mapped[UUID | None]


class MoldyWork(Owned, Base):
    __tablename__ = "moldy_work"
    __table_args__ = (
        org_fk(__tablename__, "CASCADE"),
        owner_key(),
        owned_fk("moldy_work", "parent_work_id"),
        Index("ix_moldy_work_recent", *OWNER, "updated_at", "id"),
        CheckConstraint("revision > 0 AND instruction_revision > 0"),
    )
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    main_generation: Mapped[int | None]
    parent_work_id: Mapped[UUID | None]
    execution_mode: Mapped[str]
    instruction_revision: Mapped[int] = mapped_column(default=1)
    operation: Mapped[str]
    state: Mapped[str]
    revision: Mapped[int] = mapped_column(default=1)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MoldyStep(Owned, Base):
    __tablename__ = "moldy_steps"
    __table_args__ = (
        owned_fk("moldy_work", "work_id"),
        owner_key(),
        UniqueConstraint("work_id", "step_key"),
    )
    work_id: Mapped[UUID]
    step_key: Mapped[str]
    predecessor_id: Mapped[UUID | None]
    state: Mapped[str]
    args_ref: Mapped[UUID | None]
    args_hash: Mapped[str | None]
    target_version: Mapped[str | None]
    policy_ref: Mapped[str | None]
    original_run_id: Mapped[UUID | None]
    independent_job_id: Mapped[UUID | None] = mapped_column(unique=True)
    source_ref: Mapped[UUID | None]
    attempt: Mapped[int] = mapped_column(default=0)
    error_code: Mapped[str | None]
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MoldyConfirmation(Owned, Base):
    __tablename__ = "moldy_confirmations"
    __table_args__ = (owned_fk("moldy_steps", "step_id"), UniqueConstraint("step_id", "revision"))
    step_id: Mapped[UUID]
    revision: Mapped[int]
    target_id: Mapped[UUID]
    change_hash: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decision: Mapped[str | None]
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_id: Mapped[UUID | None]


class MoldyOutbox(Owned, Base):
    __tablename__ = "moldy_outbox"
    __table_args__ = (
        owned_fk("moldy_work", "work_id"),
        owner_key(),
        UniqueConstraint("work_id", "source_ref", "kind", "revision"),
    )
    work_id: Mapped[UUID]
    source_ref: Mapped[UUID]
    kind: Mapped[str]
    revision: Mapped[int]


class MoldyDelivery(Owned, Base):
    __tablename__ = "moldy_deliveries"
    __table_args__ = (
        owned_fk("moldy_outbox", "event_id"),
        UniqueConstraint("event_id", "destination_ref"),
        Index("ix_moldy_delivery_due", "state", "next_retry_at"),
    )
    event_id: Mapped[UUID]
    destination_ref: Mapped[UUID]
    state: Mapped[str]
    attempt: Mapped[int] = mapped_column(default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    receipt: Mapped[UUID | None]
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MoldySummary(Owned, Base):
    __tablename__ = "moldy_context_summaries"
    __table_args__ = (
        owned_fk("moldy_contexts", "context_id"),
        UniqueConstraint("context_id", "through_seq", "policy_version"),
        active_index("uq_moldy_ready_summary", "context_id", condition="status = 'ready'"),
        CheckConstraint("from_seq >= 0 AND through_seq >= from_seq AND revision > 0"),
    )
    context_id: Mapped[UUID]
    from_seq: Mapped[int]
    through_seq: Mapped[int]
    policy_version: Mapped[str]
    source_refs: Mapped[list[str]] = mapped_column(JSON)
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str]
    revision: Mapped[int]


class MoldyDecision(Owned, Base):
    __tablename__ = "moldy_decisions"
    __table_args__ = (
        owned_fk("moldy_contexts", "context_id"),
        UniqueConstraint("decision_id", "revision"),
        active_index("uq_moldy_current_decision", "decision_id", condition="status = 'current'"),
    )
    context_id: Mapped[UUID]
    decision_id: Mapped[UUID]
    revision: Mapped[int]
    topic: Mapped[str]
    source_message_id: Mapped[str]
    work_id: Mapped[UUID | None]
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    supersedes: Mapped[UUID | None]
    status: Mapped[str]


class MoldySearchItem(Owned, Base):
    __tablename__ = "moldy_search_items"
    __table_args__ = (
        owned_fk("moldy_contexts", "context_id"),
        UniqueConstraint("context_id", "source_type", "source_id", "version"),
        Index("ix_moldy_search_sequence", "context_id", "seq"),
    )
    context_id: Mapped[UUID]
    source_type: Mapped[str]
    source_id: Mapped[str]
    version: Mapped[int]
    seq: Mapped[int]
    parent_ref: Mapped[str | None]
    normalized_text: Mapped[str]
    indexed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MoldyPrivateSession(Owned, Base):
    __tablename__ = "moldy_private_sessions"
    __table_args__ = (
        Index("ix_moldy_private_expiry", "expires_at"),
        Index("ix_moldy_private_login", "login_id"),
    )
    login_id: Mapped[UUID] = mapped_column(ForeignKey("login_sessions.id", ondelete="CASCADE"))
    login_epoch: Mapped[int]
    model_id: Mapped[UUID]
    policy_version: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resume_digest: Mapped[str] = mapped_column(String(64))
    lease_digest: Mapped[str | None] = mapped_column(String(64))
    encrypted: Mapped[str | None]
    revision: Mapped[int]
    pending: Mapped[UUID | None]


class PrivateTextSlot(Base):
    __tablename__ = "private_text_slots"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
