"""A chat request held until the tool connection it needs is in place.

One row per held target: a pending input (``input``), a failed input the server
retries (``retry``) or an interrupted run the server resumes (``checkpoint``).
The row is also the work list of the leader check job, so there is no separate
outbox. ``requirements`` keeps the unfiltered connection requirements (no secret
values); every response passes them through ``to_public`` first.
"""

from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.conversation_run import utc_now_naive
from app.models.resource_scope import RequiredOrgScope, resource_scope_constraints

WAITS: Final = "tool_connection_waits"
WAIT_CREDENTIALS: Final = "tool_connection_wait_credentials"
TARGET_KINDS: Final = ("input", "retry", "checkpoint")
ACTIVE: Final = ("waiting", "verifying", "continuing")
FINISHED: Final = ("released", "superseded", "canceled", "expired")
OUTCOMES: Final = ("unresolved", "check_unavailable", "continue_unavailable")
CONTINUATIONS: Final = (
    "dispatched",
    "retry_submitted",
    "resumed",
    "awaiting_other_slots",
    "rolled_back",
)
WAIT_TTL: Final = timedelta(hours=24)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(value) for value in values)})"


_ACTIVE_SQL: Final = _in("status", ACTIVE)
_DUE_SQL: Final = _in("status", ("verifying", "continuing"))
_HELD_INPUT_SQL: Final = f"{_in('target_kind', ('input', 'retry'))} AND {_ACTIVE_SQL}"
_HELD_RUN_SQL: Final = f"target_kind = 'checkpoint' AND {_ACTIVE_SQL}"


def _expires_at() -> datetime:
    return utc_now_naive() + WAIT_TTL


class ToolConnectionWait(RequiredOrgScope, Base):
    __tablename__ = WAITS
    __table_args__ = (
        *resource_scope_constraints(WAITS, system=False),
        CheckConstraint(_in("target_kind", TARGET_KINDS), name="ck_tool_conn_wait_kind"),
        CheckConstraint(_in("status", ACTIVE + FINISHED), name="ck_tool_conn_wait_status"),
        CheckConstraint(
            f"last_outcome IS NULL OR {_in('last_outcome', OUTCOMES)}",
            name="ck_tool_conn_wait_outcome",
        ),
        CheckConstraint(
            f"continuation IS NULL OR {_in('continuation', CONTINUATIONS)}",
            name="ck_tool_conn_wait_continuation",
        ),
        CheckConstraint(
            "(target_kind = 'input' AND input_id IS NOT NULL AND source_run_id IS NULL "
            "AND slots IS NULL) OR "
            "(target_kind = 'retry' AND input_id IS NOT NULL AND source_run_id IS NOT NULL "
            "AND slots IS NULL) OR "
            "(target_kind = 'checkpoint' AND input_id IS NULL AND source_run_id IS NOT NULL "
            "AND slots IS NOT NULL)",
            name="ck_tool_conn_wait_target",
        ),
        CheckConstraint(
            "status <> 'released' OR continuation IS NOT NULL",
            name="ck_tool_conn_wait_released",
        ),
        CheckConstraint(
            "check_seq >= 0 AND transient_streak >= 0 AND submit_failures >= 0",
            name="ck_tool_conn_wait_counters",
        ),
        Index(
            "uq_tool_conn_wait_active_input",
            "input_id",
            unique=True,
            postgresql_where=text(_HELD_INPUT_SQL),
            sqlite_where=text(_HELD_INPUT_SQL),
        ),
        Index(
            "uq_tool_conn_wait_active_run",
            "source_run_id",
            unique=True,
            postgresql_where=text(_HELD_RUN_SQL),
            sqlite_where=text(_HELD_RUN_SQL),
        ),
        Index(
            "ix_tool_conn_wait_due",
            "tenant_id",
            "status",
            "available_at",
            postgresql_where=text(_DUE_SQL),
            sqlite_where=text(_DUE_SQL),
        ),
        Index(
            "ix_tool_conn_wait_expiry",
            "tenant_id",
            "expires_at",
            postgresql_where=text(_ACTIVE_SQL),
            sqlite_where=text(_ACTIVE_SQL),
        ),
        Index("ix_tool_conn_wait_user", "user_id", "org_id", "status"),
        Index("ix_tool_conn_wait_conversation", "conversation_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    agent_id: Mapped[UUID]
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    target_kind: Mapped[str] = mapped_column(String(16))
    input_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("conversation_run_inputs.id", ondelete="CASCADE")
    )
    source_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="CASCADE")
    )
    slots: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON(none_as_null=True))
    requirements: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="verifying")
    check_seq: Mapped[int] = mapped_column(default=0, server_default="0")
    transient_streak: Mapped[int] = mapped_column(default=0, server_default="0")
    submit_failures: Mapped[int] = mapped_column(default=0, server_default="0")
    last_outcome: Mapped[str | None] = mapped_column(String(24))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utc_now_naive)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    lease_token: Mapped[UUID | None]
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    continuation: Mapped[str | None] = mapped_column(String(24))
    continuation_input_id: Mapped[UUID | None]
    continuation_run_id: Mapped[UUID | None]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=_expires_at)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utc_now_naive)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utc_now_naive, onupdate=utc_now_naive
    )


class ToolConnectionWaitCredential(Base):
    """One credential id named in a wait's requirements, to find waits a change wakes (D6)."""

    __tablename__ = WAIT_CREDENTIALS
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=f"fk_{WAIT_CREDENTIALS}_tenant", ondelete="RESTRICT"
        ),
        Index("ix_tool_conn_wait_credential", "tenant_id", "credential_id"),
    )

    wait_id: Mapped[UUID] = mapped_column(
        ForeignKey(f"{WAITS}.id", ondelete="CASCADE"), primary_key=True
    )
    credential_id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
