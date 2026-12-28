"""Tool ORM — greenfield schema.

A ``Tool`` row is the *user's instance* of a :class:`ToolDefinition` from
``app/tools/registry.py``. It carries the user-supplied parameter values
(``parameters`` JSON) plus an optional FK to a ``Credential`` row. The
runtime resolves both via the registry; the row itself stores no logic.

Old columns (``type``, ``provider_name``, ``connection_id``,
``parameters_schema``, ``api_url``, ``http_method``, ``auth_type``,
``is_system``, ``tags``) are dropped here. The greenfield m13 migration
rebuilds the physical table with the new columns; tests use
``Base.metadata.create_all`` so the model is the source of truth.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, SmallInteger, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.agent_link_delegation import AgentLinkDelegation
from app.models.credential_mode import CredentialModeColumns, credential_mode_check
from app.models.resource_scope import NullableOrgScope, resource_scope_constraints


class AgentToolLink(AgentLinkDelegation, Base):
    """Association object: agent <-> tool."""

    __tablename__ = "agent_tools"
    __table_args__ = {"extend_existing": True}

    pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tool_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tools.id", ondelete="CASCADE"),
        primary_key=True,
    )

    call_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    call_aliases: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )

    tool: Mapped[Tool] = relationship(lazy="joined")


class Tool(CredentialModeColumns, NullableOrgScope, Base):
    __tablename__ = "tools"
    __table_args__ = (
        *resource_scope_constraints("tools", system=True),
        CheckConstraint("risk_tier BETWEEN 0 AND 3", name="ck_tools_risk_tier"),
        CheckConstraint(
            "registration_state IN ('approved','pending','rejected')",
            name="ck_tools_registration_state",
        ),
        CheckConstraint(
            "(is_system = false) OR (user_id IS NULL)",
            name="ck_tools_system_user_null",
        ),
        credential_mode_check("tools"),
        {"extend_existing": True},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT", name="fk_tools_owner_restrict"), nullable=True
    )

    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )

    definition_key: Mapped[str] = mapped_column(String(80), nullable=False)

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    search_text: Mapped[str | None] = mapped_column(String(300))

    parameters: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)

    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="SET NULL"), nullable=True
    )

    credential: Mapped[Credential | None] = relationship(  # type: ignore[name-defined]  # noqa: F821
        "Credential", lazy="select"
    )

    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    risk_tier: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    risk_tier_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approval_default: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    registration_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="approved", server_default="approved"
    )

    last_used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
