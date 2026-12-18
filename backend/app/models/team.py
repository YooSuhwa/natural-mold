from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint as Check,
)
from sqlalchemy import (
    ForeignKeyConstraint as Fk,
)
from sqlalchemy import (
    Index,
    text,
)
from sqlalchemy import (
    UniqueConstraint as Unique,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.execution_contract import MONEY, TIME
from app.models.organization_base import Created, Identity, org_fk


class Owned(Identity, Created):
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    user_id: Mapped[UUID]


OWNER = ("tenant_id", "org_id", "user_id")


class TeamSetting(Owned, Base):
    __tablename__ = "team_settings"
    agent_id: Mapped[UUID]
    revision: Mapped[int]
    team_parent: Mapped[bool | None]
    team_peer: Mapped[bool | None]
    __table_args__ = (
        org_fk("team_settings", "CASCADE"),
        Fk(
            ["agent_id", "org_id", "tenant_id"],
            ["agents.id", "agents.org_id", "agents.tenant_id"],
            ondelete="CASCADE",
        ),
        Unique("agent_id", "revision"),
        Check("revision>0"),
    )


class Team(Owned, Base):
    __tablename__ = "team_sessions"
    request_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    branch: Mapped[str]
    budget: Mapped[Decimal | None] = mapped_column(MONEY)
    automatic: Mapped[int] = mapped_column(default=0)
    sequence: Mapped[int] = mapped_column(default=0)
    held_replies: Mapped[int] = mapped_column(default=0)
    closes_at: Mapped[datetime] = mapped_column(TIME)
    closed: Mapped[bool] = mapped_column(default=False)
    __table_args__ = (
        Unique(*OWNER, "id"),
        Unique("request_id"),
        Fk(
            ["request_id", "conversation_id"],
            ["execution_requests.request_id", "execution_requests.conversation_id"],
        ),
        Fk(
            ["conversation_id", "org_id", "tenant_id"],
            ["conversations.id", "conversations.org_id", "conversations.tenant_id"],
            ondelete="CASCADE",
        ),
        Check(
            "automatic between 0 and 10 AND held_replies>=0 AND sequence>=0 "
            "AND sequence+held_replies<=100"
        ),
    )


class Member(Owned):
    team_id: Mapped[UUID]


def team_fk() -> Fk:
    return Fk(
        [*OWNER, "team_id"], [f"team_sessions.{c}" for c in (*OWNER, "id")], ondelete="CASCADE"
    )


class Task(Member, Base):
    __tablename__ = "team_tasks"
    participant_id: Mapped[UUID]
    delegation_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    branch: Mapped[str]
    checkpoint: Mapped[str]
    number: Mapped[int]
    label: Mapped[str]
    mode: Mapped[str]
    runtime_digest: Mapped[str]
    credential_refs: Mapped[str | None]
    team_parent: Mapped[bool]
    team_peer: Mapped[bool]
    policy: Mapped[str]
    state: Mapped[str]
    waiting_for: Mapped[UUID | None]
    interrupt: Mapped[str | None]
    deadline: Mapped[datetime] = mapped_column(TIME)
    __table_args__ = (
        team_fk(),
        Unique("team_id", "id"),
        Unique("team_id", "delegation_id"),
        Unique("team_id", "number"),
        Fk(["participant_id"], ["execution_participants.participant_id"]),
        Fk(
            ["conversation_id", "org_id", "tenant_id"],
            ["conversations.id", "conversations.org_id", "conversations.tenant_id"],
            ondelete="CASCADE",
        ),
        Check("mode IN ('root','delegated','independent','dynamic')"),
        Check("number>=0 AND ((number=0)=(mode='root'))"),
    )


def task_fk(column: str) -> Fk:
    return Fk(["team_id", column], ["team_tasks.team_id", "team_tasks.id"], ondelete="CASCADE")


class Message(Member, Base):
    __tablename__ = "team_messages"
    sequence: Mapped[int]
    sender_id: Mapped[UUID]
    recipient_id: Mapped[UUID]
    source_run_id: Mapped[UUID]
    source_generation: Mapped[int]
    delivery_key: Mapped[str]
    args_digest: Mapped[str]
    kind: Mapped[str]
    body: Mapped[str]
    body_digest: Mapped[str]
    outgoing_policy: Mapped[str]
    incoming_policy: Mapped[str]
    required: Mapped[bool]
    question_id: Mapped[UUID | None]
    version: Mapped[int] = mapped_column(default=1)
    decision: Mapped[str | None]
    reason: Mapped[str | None]
    expires_at: Mapped[datetime] = mapped_column(TIME)
    accepted_at: Mapped[datetime | None] = mapped_column(TIME)
    consume_before: Mapped[datetime | None] = mapped_column(TIME)
    state: Mapped[str]
    read_at: Mapped[datetime | None] = mapped_column(TIME)
    consuming_run_id: Mapped[UUID | None]
    consuming_generation: Mapped[int | None]
    model_output_id: Mapped[str | None]
    model_event_id: Mapped[UUID | None]
    consuming_checkpoint: Mapped[str | None]
    sender_checkpoint: Mapped[str]
    recipient_checkpoint: Mapped[str]
    __table_args__ = (
        team_fk(),
        task_fk("sender_id"),
        task_fk("recipient_id"),
        Unique("team_id", "id"),
        Unique("team_id", "sequence"),
        Unique("delivery_key"),
        Unique("question_id"),
        Fk(
            ["team_id", "question_id"],
            ["team_messages.team_id", "team_messages.id"],
            ondelete="CASCADE",
        ),
        Check("sender_id<>recipient_id AND length(body) BETWEEN 1 AND 4000"),
        Check("(kind IN ('reply','decision','skip'))=(question_id IS NOT NULL)"),
        Check("kind='question' OR NOT required"),
    )


class Delivery(Member, Base):
    __tablename__ = "team_deliveries"
    task_id: Mapped[UUID]
    message_id: Mapped[UUID]
    run_id: Mapped[UUID]
    generation: Mapped[int]
    attempt: Mapped[int]
    effect_id: Mapped[UUID]
    reservation_id: Mapped[UUID]
    interrupt: Mapped[str | None]
    active: Mapped[bool]
    state: Mapped[str]
    __table_args__ = (
        team_fk(),
        task_fk("task_id"),
        Fk(
            ["team_id", "message_id"],
            ["team_messages.team_id", "team_messages.id"],
            ondelete="CASCADE",
        ),
        Fk(["effect_id"], ["execution_effects.effect_id"]),
        Fk(["reservation_id"], ["execution_reservations.reservation_id"]),
        Unique("message_id", "attempt"),
        Unique("effect_id"),
        Unique("reservation_id"),
        Check("attempt IN (1,2)"),
        Index(
            "uq_team_active_task",
            "task_id",
            unique=True,
            postgresql_where=text("active"),
            sqlite_where=text("active"),
        ),
    )


class Split(Member, Base):
    """A start call, distinct from the tool call that eventually collects its result."""

    __tablename__ = "team_invocations"
    run_id: Mapped[UUID]
    call_id: Mapped[str]
    namespace: Mapped[str]
    path: Mapped[str]
    child_agent_id: Mapped[UUID | None]
    delegation_id: Mapped[UUID]
    runtime_digest: Mapped[str]
    arguments_digest: Mapped[str]
    state: Mapped[str]
    result: Mapped[str | None]
    result_digest: Mapped[str | None]
    collected_by: Mapped[str | None]
    __table_args__ = (
        team_fk(),
        Unique(*OWNER, "id"),
        Unique("run_id", "call_id"),
        Unique("team_id", "delegation_id"),
        Fk(["run_id"], ["conversation_runs.id"], ondelete="CASCADE"),
        Check(
            "state IN ('queued','running','waiting','done','returned',"
            "'failed','cancelled','review')"
        ),
        Check("(state='returned')=(collected_by IS NOT NULL)"),
        Check("(state IN ('done','returned'))=(result_digest IS NOT NULL AND result IS NOT NULL)"),
    )


class SplitAttempt(Owned, Base):
    __tablename__ = "team_invocation_attempts"
    invocation_id: Mapped[UUID]
    generation: Mapped[int]
    lease_digest: Mapped[str]
    authority_digest: Mapped[str]
    state: Mapped[str]
    checkpoint: Mapped[str | None]
    __table_args__ = (
        Fk(
            [*OWNER, "invocation_id"],
            [f"team_invocations.{field}" for field in (*OWNER, "id")],
            ondelete="CASCADE",
        ),
        Unique("invocation_id", "generation"),
        Check(
            "generation>0 AND state IN ('ready','executing','waiting',"
            "'finished','revoked','review')"
        ),
        Index(
            "uq_team_invocation_active",
            "invocation_id",
            unique=True,
            sqlite_where=text("state IN ('ready','executing','waiting')"),
            postgresql_where=text("state IN ('ready','executing','waiting')"),
        ),
    )
