"""MCP server ORM — connection-less, credential-bound, status-tracked.

Holds the per-user configuration of a remote MCP endpoint: transport, URL or
launch command, credential reference, and the most recent connectivity status.
The actual tools exposed by the server are normalized into ``mcp_tools``
(see :mod:`app.models.mcp_tool`) so they can be enabled / disabled
independently and surfaced in the UI without re-querying the server.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship


class _Tx:
    """Transport identifiers — kept as plain string constants to stay portable
    across DB dialects (no enum table)."""

    STDIO = "stdio"
    SSE = "sse"
    STREAMABLE_HTTP = "streamable_http"


class _Status:
    UNKNOWN = "unknown"
    CONNECTED = "connected"
    AUTH_NEEDED = "auth_needed"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    DISABLED = "disabled"


MAX_CALL_TIMEOUT_SECONDS = 300

from app.database import Base  # noqa: E402  — import after constants for clarity
from app.models.credential_mode import CredentialModeColumns, credential_mode_check  # noqa: E402
from app.models.resource_scope import NullableOrgScope, resource_scope_constraints  # noqa: E402


class McpServer(CredentialModeColumns, NullableOrgScope, Base):
    __tablename__ = "mcp_servers"
    __table_args__ = (
        *resource_scope_constraints("mcp_servers", system=True),
        credential_mode_check("mcp_servers"),
        CheckConstraint(
            "registration_state IN ('approved','pending','rejected')",
            name="ck_mcp_servers_registration_state",
        ),
        CheckConstraint(
            f"call_timeout_seconds BETWEEN 1 AND {MAX_CALL_TIMEOUT_SECONDS}",
            name="ck_mcp_servers_call_timeout_seconds",
        ),
        {"extend_existing": True},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT", name="fk_mcp_servers_owner_restrict"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    transport: Mapped[str] = mapped_column(String(20), nullable=False)

    url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    command: Mapped[str | None] = mapped_column(String(500), nullable=True)
    args: Mapped[list | None] = mapped_column(JSON, nullable=True, default=list)

    env_vars: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)
    headers: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)
    approval_default: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    call_timeout_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    registration_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="approved", server_default="approved"
    )
    registration_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)

    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="SET NULL"), nullable=True
    )
    credential: Mapped[Credential | None] = relationship(  # type: ignore[name-defined]  # noqa: F821
        "Credential", lazy="select", foreign_keys="[McpServer.credential_id]"
    )

    status: Mapped[str] = mapped_column(String(20), nullable=False, default=_Status.UNKNOWN)
    last_pinged_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_tool_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    health_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    health_polled_at: Mapped[datetime | None] = mapped_column(nullable=True)
    health_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )


TRANSPORTS = (_Tx.STDIO, _Tx.SSE, _Tx.STREAMABLE_HTTP)
STATUSES = (
    _Status.UNKNOWN,
    _Status.CONNECTED,
    _Status.AUTH_NEEDED,
    _Status.UNREACHABLE,
    _Status.TIMEOUT,
    _Status.DISABLED,
)
