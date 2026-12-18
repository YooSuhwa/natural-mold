from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Identity, Timestamps, org_fk


class Owner(Identity, Timestamps):
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))


class SkillIntake(Owner, Base):
    __tablename__ = "skill_intakes"
    __table_args__ = (
        org_fk(__tablename__, "CASCADE"),
        UniqueConstraint("tenant_id", "org_id", "user_id", "key", name="uq_intake_key"),
        UniqueConstraint("id", "tenant_id", "org_id", "user_id", name="uq_intake_scope"),
    )
    key: Mapped[str] = mapped_column(String(64))
    body_digest: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(30))
    source_ref: Mapped[dict] = mapped_column(JSON)
    target_id: Mapped[UUID | None]
    revision_id: Mapped[UUID | None]
    content_hash: Mapped[str] = mapped_column(String(64))
    profile_digest: Mapped[str] = mapped_column(String(64))
    job_id: Mapped[UUID | None]
    generation: Mapped[int] = mapped_column(default=0)
    inspection_id: Mapped[UUID | None]
    state: Mapped[str] = mapped_column(String(30))
    approved_digest: Mapped[str | None] = mapped_column(String(64))
    approval_id: Mapped[UUID | None]
    result: Mapped[dict | None] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SkillInspection(Owner, Base):
    __tablename__ = "skill_inspections"
    __table_args__ = (
        org_fk(__tablename__, "CASCADE"),
        ForeignKeyConstraint(
            ["intake_id", "tenant_id", "org_id", "user_id"],
            [
                "skill_intakes.id",
                "skill_intakes.tenant_id",
                "skill_intakes.org_id",
                "skill_intakes.user_id",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint("intake_id", "generation", "attempt", name="uq_inspection_attempt"),
        UniqueConstraint(
            "id", "intake_id", "tenant_id", "org_id", "user_id", name="uq_inspection_scope"
        ),
    )
    intake_id: Mapped[UUID]
    generation: Mapped[int]
    attempt: Mapped[int]
    content_hash: Mapped[str] = mapped_column(String(64))
    profile_digest: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    report_digest: Mapped[str] = mapped_column(String(64))
    report: Mapped[dict] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SkillInstallation(Owner, Base):
    __tablename__ = "skill_installations"
    __table_args__ = (
        org_fk(__tablename__, "CASCADE"),
        ForeignKeyConstraint(
            ["inspection_id", "intake_id", "tenant_id", "org_id", "user_id"],
            [
                "skill_inspections.id",
                "skill_inspections.intake_id",
                "skill_inspections.tenant_id",
                "skill_inspections.org_id",
                "skill_inspections.user_id",
            ],
        ),
        UniqueConstraint("skill_id", "revision_id", name="uq_skill_installation_revision"),
    )
    skill_id: Mapped[UUID] = mapped_column(ForeignKey("skills.id", ondelete="CASCADE"))
    revision_id: Mapped[UUID] = mapped_column(ForeignKey("skill_revisions.id", ondelete="CASCADE"))
    intake_id: Mapped[UUID]
    inspection_id: Mapped[UUID | None]
    decision_digest: Mapped[str | None] = mapped_column(String(64))
    hold_state: Mapped[str] = mapped_column(String(16))
    grace_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlatformSkillInspection(Identity, Timestamps, Base):
    __tablename__ = "platform_skill_inspections"
    version_id: Mapped[UUID]
    fingerprint: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    report: Mapped[dict] = mapped_column(JSON)
    report_digest: Mapped[str] = mapped_column(String(64))


class SkillCatalogVerdict(Base):
    __tablename__ = "skill_catalog_verdicts"
    version_id: Mapped[UUID] = mapped_column(primary_key=True)
    inspection_id: Mapped[UUID] = mapped_column(ForeignKey("platform_skill_inspections.id"))
    content_hash: Mapped[str] = mapped_column(String(64))
    profile_digest: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GitHubRequestWindow(Base):
    """One server-wide budget. No account, repository, URL or tenant metadata."""

    __tablename__ = "skill_github_request_window"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    hits: Mapped[list[float]] = mapped_column(JSON)
    resume_at: Mapped[float]
