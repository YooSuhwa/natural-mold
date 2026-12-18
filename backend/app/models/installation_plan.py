"""Installer-owned plans and immutable, revision-scoped tool requirements."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import org_fk


class SkillToolRequirement(Base):
    __tablename__ = "skill_tool_requirements"
    __table_args__ = (org_fk("skill_tool_requirements"),)
    skill_revision_id: Mapped[UUID] = mapped_column(
        ForeignKey("skill_revisions.id", ondelete="CASCADE"), primary_key=True
    )
    logical_key: Mapped[str] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    kind: Mapped[str]
    target_id: Mapped[UUID]
    definition_digest: Mapped[str]
    required: Mapped[bool]
    exposure: Mapped[str]
    operations: Mapped[list[str]] = mapped_column(JSON)


class InstallationPlan(Base):
    __tablename__ = "installation_plans"
    __table_args__ = (
        org_fk("installation_plans"),
        UniqueConstraint("tenant_id", "org_id", "actor_id", "client_request_id"),
        UniqueConstraint("tenant_id", "org_id", "plan_id"),
    )
    plan_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    client_request_id: Mapped[UUID]
    item_id: Mapped[UUID]
    version_id: Mapped[UUID]
    previous_id: Mapped[UUID | None]
    plan_digest: Mapped[str]
    confirmation_digest: Mapped[str | None]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    marketplace_installation_id: Mapped[UUID | None]


class InstallationDependency(Base):
    __tablename__ = "installation_dependencies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "org_id", "plan_id"],
            [
                "installation_plans.tenant_id",
                "installation_plans.org_id",
                "installation_plans.plan_id",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint("marketplace_installation_id", "manifest_version", "path", "logical_key"),
    )
    plan_id: Mapped[UUID] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(primary_key=True)
    logical_key: Mapped[str] = mapped_column(primary_key=True)
    manifest_version: Mapped[int] = mapped_column(default=2)
    marketplace_installation_id: Mapped[UUID | None]
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    kind: Mapped[str]
    required: Mapped[bool]
    version: Mapped[str]
    status: Mapped[str]
    operations: Mapped[list[str]] = mapped_column(JSON)
    target_id: Mapped[UUID | None]
    inspection_id: Mapped[UUID | None]
    version_pin: Mapped[str | None]
    intake_id: Mapped[UUID | None]
    installation_id: Mapped[UUID | None]
    skill_revision_id: Mapped[UUID | None]
    connection_id: Mapped[UUID | None]
    connection_revision: Mapped[str | None]
    report_digest: Mapped[str | None]
    decision_digest: Mapped[str | None]
    reused: Mapped[bool] = mapped_column(default=False)
