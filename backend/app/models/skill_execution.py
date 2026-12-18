"""Server-owned plan v2. Attempts, reservations and charges remain on the S0 ledger."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    ForeignKey,
    Index,
    func,
    text,
)
from sqlalchemy import (
    CheckConstraint as Check,
)
from sqlalchemy import (
    ForeignKeyConstraint as Fk,
)
from sqlalchemy import (
    UniqueConstraint as Unique,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.execution_contract import MONEY, TIME, run_ref, sha

SCOPE = ("tenant_id", "org_id", "user_id", "conversation_id")


def parent(table: str, key: str) -> Fk:
    return Fk([*SCOPE, key], [f"{table}.{c}" for c in (*SCOPE, key)])


class Org:
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(TIME, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        TIME, server_default=func.now(), onupdate=func.now()
    )


class Private(Org):
    user_id: Mapped[UUID]
    conversation_id: Mapped[UUID]


class ApprovalOverride(Org, Base):
    __tablename__ = "agent_approval_overrides"
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int]
    changes: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        Check("revision>0"),
        Fk(
            ["agent_id", "org_id", "tenant_id"],
            ["agents.id", "agents.org_id", "agents.tenant_id"],
            ondelete="CASCADE",
        ),
        Fk(["org_id", "tenant_id"], ["organizations.id", "organizations.tenant_id"]),
    )


class SkillProfile(Base):
    __tablename__ = "skill_execution_profiles"
    profile_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_item_id: Mapped[UUID]
    source_version_id: Mapped[UUID]
    distribution_sha256: Mapped[str]
    installed_sha256: Mapped[str]
    hash_version: Mapped[int]
    spec: Mapped[dict] = mapped_column(JSON)
    state: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(TIME, server_default=func.now())
    __table_args__ = (
        Unique("source_version_id", "installed_sha256", "hash_version"),
        sha("distribution_sha256"),
        sha("installed_sha256"),
        Check("state IN ('active','retired') AND hash_version>0"),
    )


class SkillPolicySnapshot(Private, Base):
    __tablename__ = "skill_policy_snapshots"
    snapshot_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent_id: Mapped[UUID]
    policy_version: Mapped[str]
    origin: Mapped[str]
    rules_digest: Mapped[str]
    permissions_digest: Mapped[str]
    __table_args__ = (
        Unique(*SCOPE, "snapshot_id"),
        Unique(*SCOPE, "policy_version"),
        sha("rules_digest"),
        sha("permissions_digest"),
        Check("origin IN ('default','explicit','legacy_unknown')"),
    )


class SkillPlan(Private, Base):
    __tablename__ = "skill_execution_plans"
    plan_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    scope_kind: Mapped[str] = mapped_column(default="org")
    request_id: Mapped[UUID]
    path_id: Mapped[UUID]
    root_run_id: Mapped[UUID | None]
    slot: Mapped[str]
    call_id: Mapped[str]
    snapshot_id: Mapped[UUID]
    profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("skill_execution_profiles.profile_id")
    )
    plan: Mapped[dict] = mapped_column(JSON)
    plan_digest: Mapped[str]
    decision: Mapped[str]
    reasons: Mapped[list] = mapped_column(JSON)
    state: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(TIME)
    __table_args__ = (
        Unique(*SCOPE, "plan_id"),
        Unique("request_id", "path_id", "slot"),
        Unique("request_id", "path_id", "call_id"),
        parent("skill_policy_snapshots", "snapshot_id"),
        run_ref("root_run_id"),
        Fk(
            ["root_run_id", "conversation_id"],
            ["conversation_runs.id", "conversation_runs.conversation_id"],
        ),
        Check("scope_kind='org'"),
        Fk(
            ["tenant_id", "scope_kind", "org_id", "request_id"],
            [
                "execution_requests.tenant_id",
                "execution_requests.scope_kind",
                "execution_requests.scope_id",
                "execution_requests.request_id",
            ],
        ),
        sha("plan_digest"),
        Check("decision IN ('AUTO','BLOCK','ASK','CONNECT')"),
        Check(
            "state IN ('waiting','approved','rejected','blocked','expired',"
            "'canceled','dispatching','completed','unknown','failed')"
        ),
    )


class SkillPlanRun(Private, Base):
    __tablename__ = "skill_plan_runs"
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(primary_key=True)
    call_id: Mapped[str]
    __table_args__ = (
        parent("skill_execution_plans", "plan_id"),
        run_ref("run_id"),
        Fk(
            ["run_id", "conversation_id"],
            ["conversation_runs.id", "conversation_runs.conversation_id"],
        ),
        Unique("run_id", "call_id"),
    )


class SkillAction(Private, Base):
    __tablename__ = "skill_approval_actions"
    approval_id: Mapped[UUID] = mapped_column(ForeignKey("approval_requests.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[UUID]
    plan_digest: Mapped[str]
    __table_args__ = (
        parent("skill_execution_plans", "plan_id"),
        Unique("approval_id", "plan_id"),
        Check("position>=0"),
        sha("plan_digest"),
    )


class ImageBatch(Private, Base):
    __tablename__ = "skill_image_batches"
    batch_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    scope_kind: Mapped[str] = mapped_column(default="org")
    request_id: Mapped[UUID]
    path_id: Mapped[UUID]
    maximum: Mapped[Decimal] = mapped_column(MONEY)
    currency: Mapped[str]
    rate_version: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(TIME)
    consent: Mapped[str | None]
    state: Mapped[str]
    __table_args__ = (
        Unique(*SCOPE, "batch_id"),
        Check("scope_kind='org'"),
        Fk(
            ["tenant_id", "scope_kind", "org_id", "request_id"],
            [
                "execution_requests.tenant_id",
                "execution_requests.scope_kind",
                "execution_requests.scope_id",
                "execution_requests.request_id",
            ],
        ),
        Check("currency='USD' AND maximum>0"),
        Check("state IN ('prepared','waiting','approved','closed','canceled')"),
        Index(
            "uq_skill_batch_prepared",
            "request_id",
            "path_id",
            unique=True,
            postgresql_where=text("state='prepared'"),
            sqlite_where=text("state='prepared'"),
        ),
    )


class ImageItem(Private, Base):
    __tablename__ = "skill_image_items"
    item_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    batch_id: Mapped[UUID]
    position: Mapped[int]
    fingerprint: Mapped[str]
    preview: Mapped[str]
    maximum: Mapped[Decimal] = mapped_column(MONEY)
    plan_id: Mapped[UUID | None]
    state: Mapped[str]
    __table_args__ = (
        Unique("tenant_id", "org_id", "item_id"),
        Unique("batch_id", "position"),
        Unique("plan_id"),
        parent("skill_image_batches", "batch_id"),
        parent("skill_execution_plans", "plan_id"),
        Check("position IN (0,1) AND maximum>0"),
        Check("state IN ('unused','bound','sent','canceled')"),
        sha("fingerprint"),
    )


class SkillCost(Org, Base):
    __tablename__ = "skill_cost_reservations"
    scope_kind: Mapped[str] = mapped_column(default="org")
    item_id: Mapped[UUID] = mapped_column(primary_key=True)
    effect_id: Mapped[UUID] = mapped_column(unique=True)
    reservation_id: Mapped[UUID] = mapped_column(unique=True)
    provider: Mapped[str]
    receipt: Mapped[str | None]
    transport_started: Mapped[bool] = mapped_column(server_default=text("true"))
    image_sha256: Mapped[str | None]
    __table_args__ = (
        Unique("provider", "receipt"),
        Check("scope_kind='org'"),
        Fk(
            ["tenant_id", "org_id", "item_id"],
            [
                "skill_image_items.tenant_id",
                "skill_image_items.org_id",
                "skill_image_items.item_id",
            ],
        ),
        Fk(
            ["tenant_id", "scope_kind", "org_id", "reservation_id", "effect_id"],
            [
                "execution_reservations.tenant_id",
                "execution_reservations.scope_kind",
                "execution_reservations.scope_id",
                "execution_reservations.reservation_id",
                "execution_reservations.effect_id",
            ],
        ),
    )
