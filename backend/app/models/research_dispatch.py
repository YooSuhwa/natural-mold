"""Provider-specific references. S0 owns the send state and monetary ledger."""

from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import org_fk


def _ref(target: str, key: str):
    return ForeignKeyConstraint(
        ["tenant_id", "scope_kind", "org_id", key],
        [f"execution_{target}.{col}" for col in ("tenant_id", "scope_kind", "scope_id", key)],
    )


class ResearchRun(Base):
    __tablename__ = "research_runs"
    __table_args__ = (
        org_fk("research_runs"),
        _ref("requests", "request_id"),
        CheckConstraint("scope_kind='org'"),
        UniqueConstraint("tenant_id", "org_id", "request_id"),
        UniqueConstraint("run_id"),
    )
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    scope_kind: Mapped[str] = mapped_column(default="org")
    run_id: Mapped[UUID]
    policy_digest: Mapped[str]


class ResearchAttempt(Base):
    __tablename__ = "research_attempts"
    __table_args__ = (
        _ref("attempts", "attempt_id"),
        CheckConstraint("scope_kind='org'"),
        ForeignKeyConstraint(
            ["tenant_id", "org_id", "request_id"],
            ["research_runs.tenant_id", "research_runs.org_id", "research_runs.request_id"],
        ),
        UniqueConstraint("request_id", "path_id", "query_digest", "provider"),
        Index("ix_research_attempts_month", "tenant_id", "org_id", "month_start"),
    )
    attempt_id: Mapped[UUID] = mapped_column(primary_key=True)
    request_id: Mapped[UUID]
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    scope_kind: Mapped[str] = mapped_column(default="org")
    path_id: Mapped[UUID]
    provider: Mapped[str]
    query_digest: Mapped[str]
    month_start: Mapped[date]
    credits: Mapped[int]


class ResearchProbe(Base):
    __tablename__ = "research_probes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "actor_id", "key_digest"),
        Index("ix_research_probe_rate", "tenant_id", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    key_digest: Mapped[str]
    plan_digest: Mapped[str]
    outcome: Mapped[str]
    latency_ms: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
