"""Durable v1 identities, effect attempts and ledger allocations."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint as Check
from sqlalchemy import DateTime, ForeignKey, Index, Numeric, func, text
from sqlalchemy import ForeignKeyConstraint as Fk
from sqlalchemy import UniqueConstraint as Unique
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.database import Base

K = ("tenant_id", "scope_kind", "scope_id")
MONEY = Numeric(20, 8)
TIME = DateTime(timezone=True)


def ref(parent: str, *cols: str) -> Fk:
    return Fk([*K, *cols], [f"execution_{parent}.{col}" for col in (*K, *cols)])


def run_ref(col: str) -> Fk:
    return Fk(
        [col, "tenant_id", "org_id"],
        ["conversation_runs.id", "conversation_runs.tenant_id", "conversation_runs.org_id"],
    )


def scoped(*cols: str) -> tuple:
    return (
        Check(
            "(scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR "
            "(scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)"
        ),
        Fk(["org_id", "tenant_id"], ["organizations.id", "organizations.tenant_id"]),
        Unique(*K, *cols),
    )


def sha(col: str) -> Check:
    return Check(f"{col} ~ '^[0-9a-f]{{64}}$'").ddl_if(dialect="postgresql")


class Versioned:
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    created_at: Mapped[datetime] = mapped_column(TIME, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        TIME, server_default=func.now(), onupdate=func.now()
    )
    row_version: Mapped[int] = mapped_column(server_default="1")

    @declared_attr.directive
    @classmethod
    def __mapper_args__(cls) -> dict:
        return {"version_id_col": cls.row_version}


class Scoped(Versioned):
    org_id: Mapped[UUID | None]
    scope_kind: Mapped[str]
    scope_id: Mapped[UUID]


class ExecutionRequest(Scoped, Base):
    __tablename__ = "execution_requests"
    request_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_kind: Mapped[str]
    source_id: Mapped[str]
    caller_user_id: Mapped[UUID | None]
    target_id: Mapped[UUID]
    input_id: Mapped[UUID | None]
    conversation_id: Mapped[UUID | None]
    revision: Mapped[int]
    accept_key: Mapped[str]
    input_digest: Mapped[str]
    digest_key_version: Mapped[str]
    config_digest: Mapped[str]
    origin_request_id: Mapped[UUID | None]
    origin_run_id: Mapped[UUID | None]
    root_run_id: Mapped[UUID | None]
    accepted_at: Mapped[datetime] = mapped_column(TIME, server_default=func.now())
    deadline: Mapped[datetime] = mapped_column(TIME)
    timezone: Mapped[str]
    contract_version: Mapped[int] = mapped_column(server_default="1")
    state: Mapped[str] = mapped_column(default="accepted")
    __table_args__ = (
        Check(
            "caller_user_id IS NOT NULL OR source_kind IN "
            "('memory_index','health_check','llm_system')"
        ),
        *scoped("request_id"),
        Unique(*K, "accept_key"),
        Unique("request_id", "conversation_id"),
        Unique("input_id", "revision"),
        Fk([*K, "origin_request_id"], [f"execution_requests.{c}" for c in (*K, "request_id")]),
        run_ref("root_run_id"),
        Fk(
            ["input_id", "conversation_id"],
            ["conversation_run_inputs.id", "conversation_run_inputs.conversation_id"],
        ),
        Fk(
            ["conversation_id", "org_id", "tenant_id"],
            ["conversations.id", "conversations.org_id", "conversations.tenant_id"],
        ),
        Check("input_id IS NULL OR conversation_id IS NOT NULL"),
        Check("org_id IS NOT NULL OR (root_run_id IS NULL AND conversation_id IS NULL)"),
        Check("revision > 0 AND contract_version=1"),
        sha("accept_key"),
        sha("input_digest"),
        sha("config_digest"),
        Check(
            "state IN "
            "('accepted','running','waiting','succeeded','failed','superseded','expired','canceled')"
        ),
        Index("ix_execution_expiry", *K, "state", "deadline"),
    )


class Participant(Scoped, Base):
    __tablename__ = "execution_participants"
    participant_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID]
    run_id: Mapped[UUID | None]
    job_id: Mapped[UUID | None]
    retired_run_id: Mapped[UUID | None]
    path_id: Mapped[UUID]
    parent_path_id: Mapped[UUID | None]
    run_source: Mapped[str]
    invoker_type: Mapped[str]
    caller_user_id: Mapped[UUID | None]
    actor_agent_id: Mapped[UUID | None]
    resource_owner_user_id: Mapped[UUID | None]
    on_behalf_of_user_id: Mapped[UUID | None]
    credential_subject_user_id: Mapped[UUID | None]
    billing_scope: Mapped[str]
    policy_version: Mapped[str]
    __table_args__ = (
        Check(
            "caller_user_id IS NOT NULL OR run_source IN "
            "('memory_index','health_check','llm_system')"
        ),
        *scoped("participant_id"),
        ref("requests", "request_id"),
        run_ref("run_id"),
        Unique(*K, "request_id", "path_id", "participant_id"),
        Unique(
            *K,
            "request_id",
            "run_id",
            "job_id",
            "retired_run_id",
            "path_id",
            postgresql_nulls_not_distinct=True,
        ),
        Unique("run_id", "path_id"),
        Check(
            "((run_id IS NOT NULL OR retired_run_id IS NOT NULL) <> (job_id IS NOT NULL)) "
            "AND (run_id IS NULL OR retired_run_id IS NULL)"
        ),
        Check(
            "run_id IS NULL OR (org_id IS NOT NULL AND actor_agent_id IS NOT NULL AND "
            "resource_owner_user_id IS NOT NULL AND on_behalf_of_user_id IS NOT NULL AND "
            "credential_subject_user_id IS NOT NULL)"
        ),
    )


class Continuation(Scoped, Base):
    __tablename__ = "execution_continuations"
    continuation_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID]
    wait_kind: Mapped[str]
    wait_ref: Mapped[str]
    decision_ref: Mapped[str]
    target_run_id: Mapped[UUID | None]
    resumed_run_id: Mapped[UUID | None]
    input_revision: Mapped[int]
    consumed_at: Mapped[datetime | None] = mapped_column(TIME)
    __table_args__ = (
        *scoped("continuation_id"),
        ref("requests", "request_id"),
        Unique(*K, "wait_kind", "wait_ref", "decision_ref"),
        run_ref("target_run_id"),
        run_ref("resumed_run_id"),
        Check(
            "input_revision > 0 AND (org_id IS NOT NULL OR (target_run_id IS NULL AND "
            "resumed_run_id IS NULL))"
        ),
    )


class Effect(Scoped, Base):
    __tablename__ = "execution_effects"
    effect_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID]
    path_id: Mapped[UUID]
    call_id: Mapped[str]
    slot_key: Mapped[str]
    effect_kind: Mapped[str]
    item_key: Mapped[str] = mapped_column(default="single")
    args_digest: Mapped[str]
    plan_digest: Mapped[str]
    idempotency_class: Mapped[str]
    state: Mapped[str] = mapped_column(default="planned")
    provider_ref: Mapped[str | None]
    result_ref: Mapped[str | None]
    __table_args__ = (
        *scoped("effect_id"),
        ref("requests", "request_id"),
        Unique(*K, "request_id", "path_id", "slot_key", "effect_kind", "item_key"),
        Unique(*K, "request_id", "path_id", "effect_id"),
        sha("args_digest"),
        sha("plan_digest"),
        Check("idempotency_class IN ('read','key','none')"),
        Check(
            "state IN "
            "('planned','claimed','dispatching','completed','auth_rejected','unknown','canceled')"
        ),
        Index("ix_execution_effect_state", *K, "state", "updated_at"),
    )


class Attempt(Scoped, Base):
    __tablename__ = "execution_attempts"
    attempt_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID]
    path_id: Mapped[UUID]
    effect_id: Mapped[UUID]
    participant_id: Mapped[UUID]
    attempt_no: Mapped[int]
    owner_generation: Mapped[int]
    run_id: Mapped[UUID | None]
    storage_id: Mapped[str | None]
    spend_event_id: Mapped[UUID | None]
    started_at: Mapped[datetime] = mapped_column(TIME, server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(TIME)
    outcome: Mapped[str | None]
    purpose: Mapped[str | None]
    model_id: Mapped[UUID | None] = mapped_column(ForeignKey("models.id", ondelete="SET NULL"))
    route_key: Mapped[str | None]
    transport: Mapped[str | None]
    error_kind: Mapped[str | None]
    http_status: Mapped[int | None]
    provider_request_id: Mapped[str | None]
    response_model: Mapped[str | None]
    first_token_ms: Mapped[int | None]
    latency_ms: Mapped[int | None]
    tokens_in: Mapped[int | None]
    tokens_out: Mapped[int | None]
    tokens_cached: Mapped[int | None]
    cost_source: Mapped[str | None]
    lost_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    token_used_at: Mapped[datetime | None] = mapped_column(TIME)
    __table_args__ = (
        Index("ix_execution_attempts_org_started", "org_id", "started_at", "attempt_id"),
        *scoped("attempt_id"),
        Check("cost_source IN ('provider','catalog','estimate','unknown')"),
        Unique(*K, "effect_id", "attempt_id"),
        ref("effects", "request_id", "path_id", "effect_id"),
        ref("participants", "request_id", "path_id", "participant_id"),
        run_ref("run_id"),
        Fk(
            ["run_id", "storage_id"],
            [
                "conversation_run_tool_receipts.run_id",
                "conversation_run_tool_receipts.tool_call_id",
            ],
        ),
        Check("storage_id IS NULL OR (run_id IS NOT NULL AND org_id IS NOT NULL)"),
        Check("storage_id IS NULL OR spend_event_id IS NULL"),
        Unique("tenant_id", "spend_event_id"),
        Fk(["tenant_id", "spend_event_id"], ["spend_events.tenant_id", "spend_events.event_id"]),
        Unique(*K, "effect_id", "attempt_no"),
        Check("attempt_no > 0 AND owner_generation > 0"),
        Index(
            "uq_execution_active_attempt",
            "effect_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
    )


class Reservation(Scoped, Base):
    __tablename__ = "execution_reservations"
    reservation_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    effect_id: Mapped[UUID]
    quote_id: Mapped[UUID | None]
    billing_kind: Mapped[str]
    provider: Mapped[str]
    currency: Mapped[str] = mapped_column(default="USD")
    rate_version: Mapped[str]
    quote_kind: Mapped[str] = mapped_column(default="fixed", server_default="fixed")
    max_amount: Mapped[Decimal] = mapped_column(MONEY)
    actual_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    state: Mapped[str] = mapped_column(default="reserved")
    expires_at: Mapped[datetime | None] = mapped_column(TIME)
    reconciliation_ref: Mapped[str | None]
    __table_args__ = (
        *scoped("reservation_id"),
        ref("effects", "effect_id"),
        Unique(*K, "effect_id"),
        Unique(*K, "reservation_id", "effect_id"),
        Check("max_amount>=0 AND actual_amount>=0 AND currency='USD'"),
        Check("quote_kind IN ('fixed','estimate')"),
        Check("state IN ('reserved','dispatching','confirmed','settled','released','unknown')"),
        Index("ix_execution_hold_expiry", "tenant_id", "state", "expires_at"),
        Index("ix_execution_hold_age", "tenant_id", "state", "updated_at"),
    )


class BudgetPeriod(Versioned, Base):
    __tablename__ = "execution_budget_periods"
    period_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    axis: Mapped[str]
    subject_key: Mapped[str]
    period_kind: Mapped[str]
    period_start: Mapped[datetime] = mapped_column(TIME)
    lifetime_limit: Mapped[Decimal | None] = mapped_column(MONEY)
    period_end: Mapped[datetime | None] = mapped_column(TIME)
    currency: Mapped[str] = mapped_column(default="USD")
    held: Mapped[Decimal] = mapped_column(MONEY, default=0, server_default="0")
    posted: Mapped[Decimal] = mapped_column(MONEY, default=0, server_default="0")
    __table_args__ = (
        Unique("tenant_id", "period_id"),
        Unique("tenant_id", "axis", "subject_key", "period_kind", "period_start", "currency"),
        Check("currency='USD' AND period_kind IN ('week','month','lifetime')"),
    )


class Allocation(Scoped, Base):
    __tablename__ = "execution_reservation_scopes"
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    reservation_id: Mapped[UUID] = mapped_column(primary_key=True)
    period_id: Mapped[UUID] = mapped_column(primary_key=True)
    allocated: Mapped[Decimal] = mapped_column(MONEY)
    released: Mapped[Decimal] = mapped_column(MONEY, default=0)
    drawn: Mapped[Decimal] = mapped_column(MONEY, default=0, server_default="0")
    __table_args__ = (
        *scoped("reservation_id", "period_id"),
        ref("reservations", "reservation_id"),
        Fk(
            ["tenant_id", "period_id"],
            ["execution_budget_periods.tenant_id", "execution_budget_periods.period_id"],
        ),
        Check("released>=0 AND released<=allocated"),
        Index("ix_execution_period_holds", "tenant_id", "period_id", "reservation_id"),
    )


class CompanyCharge(Versioned, Base):
    __tablename__ = "execution_company_charges"
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    occurred_on: Mapped[date]
    amount_usd: Mapped[Decimal] = mapped_column(MONEY)
    source_kind: Mapped[str]
    direction: Mapped[int]
    posted_at: Mapped[datetime] = mapped_column(TIME, server_default=func.now())
    __table_args__ = (
        Check("amount_usd>=0 AND direction IN (-1,1)"),
        Index("ix_execution_company_day", "tenant_id", "occurred_on"),
    )


class ChargeLink(Scoped, Base):
    __tablename__ = "execution_charge_links"
    charge_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    reservation_id: Mapped[UUID]
    effect_id: Mapped[UUID]
    attempt_id: Mapped[UUID]
    event_id: Mapped[UUID]
    spend_event_id: Mapped[UUID | None]
    company_event_id: Mapped[UUID | None]
    source_key: Mapped[str]
    line_key: Mapped[str]
    amount: Mapped[Decimal] = mapped_column(MONEY)
    ledger_kind: Mapped[str]
    occurred_on: Mapped[date]
    state: Mapped[str]
    correction_of: Mapped[UUID | None]
    direction: Mapped[int]
    evidence_ref: Mapped[str]
    __table_args__ = (
        *scoped("charge_id"),
        ref("reservations", "reservation_id", "effect_id"),
        ref("attempts", "effect_id", "attempt_id"),
        Unique("tenant_id", "event_id", "line_key"),
        Unique("tenant_id", "source_key"),
        Fk([*K, "correction_of"], [f"execution_charge_links.{c}" for c in (*K, "charge_id")]),
        Fk(["tenant_id", "spend_event_id"], ["spend_events.tenant_id", "spend_events.event_id"]),
        Fk(
            ["tenant_id", "company_event_id"],
            ["execution_company_charges.tenant_id", "execution_company_charges.event_id"],
        ),
        Check("amount>=0 AND direction IN (-1,1) AND (direction=-1)=(correction_of IS NOT NULL)"),
        Check(
            "(spend_event_id IS NOT NULL AND company_event_id IS NULL AND ledger_kind='spend' "
            "AND spend_event_id=event_id) OR (company_event_id IS NOT NULL AND spend_event_id "
            "IS NULL AND ledger_kind='company' AND company_event_id=event_id)"
        ),
    )
