from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class LlmRoute(Base):
    __tablename__ = "llm_routes"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_llm_routes"),
        Index(
            "uq_llm_routes_target",
            "tenant_id",
            "model_id",
            "credential_id",
            "base_url",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(default=uuid4, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", name="fk_llm_routes_tenant", ondelete="CASCADE")
    )
    model_id: Mapped[UUID] = mapped_column(
        ForeignKey("models.id", name="fk_llm_routes_model", ondelete="CASCADE")
    )
    credential_id: Mapped[UUID] = mapped_column(
        ForeignKey("credentials.id", name="fk_llm_routes_credential", ondelete="RESTRICT")
    )
    provider: Mapped[str] = mapped_column(String(50))
    model_name: Mapped[str] = mapped_column(String(200))
    base_url: Mapped[str | None] = mapped_column(String(500))
    priority: Mapped[int] = mapped_column(default=0, server_default="0")
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    row_version: Mapped[int] = mapped_column(default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LlmRouteHealth(Base):
    __tablename__ = "llm_route_health"
    __table_args__ = (
        PrimaryKeyConstraint("scope_kind", "scope_key", name="pk_llm_route_health"),
        CheckConstraint("scope_kind IN ('endpoint','key')", name="ck_llm_route_health_kind"),
        CheckConstraint("state IN ('closed','open','half_open')", name="ck_llm_route_health_state"),
    )

    scope_kind: Mapped[str] = mapped_column(String(10), primary_key=True)
    scope_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(10), server_default="closed")
    failures: Mapped[int] = mapped_column(server_default="0")
    failure_times: Mapped[list[str]] = mapped_column(JSON, server_default="[]")
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    open_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    open_seconds: Mapped[int] = mapped_column(server_default="60")
    last_error_kind: Mapped[str | None] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
