"""MCP tool ORM — per-server tool metadata cache.

Discovery (``app/mcp/discovery.py``) populates this table by calling
``list_tools`` on a connected MCP server. The unique constraint on
``(server_id, name)`` makes the discovery routine an idempotent upsert.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, query_expression, relationship

from app.database import Base
from app.models.agent_link_delegation import AgentLinkDelegation


class AgentMcpToolLink(AgentLinkDelegation, Base):
    """Association object: agent <-> MCP tool.

    Created in m25 to complete the m5 follow-up — until now MCP tools
    couldn't be bound per-agent, so chat_service.build_tools_config skipped
    them entirely. With this link the unified Tools+Skills dialog can let
    users pick MCP tools alongside regular Tool rows.
    """

    __tablename__ = "agent_mcp_tools"
    __table_args__ = {"extend_existing": True}

    pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    mcp_tool_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("mcp_tools.id", ondelete="CASCADE"),
        primary_key=True,
    )

    call_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    call_aliases: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )

    mcp_tool: Mapped[McpTool] = relationship(lazy="joined")


class McpTool(Base):
    __tablename__ = "mcp_tools"
    __table_args__ = (
        UniqueConstraint("server_id", "name", name="uq_mcp_tools_server_name"),
        CheckConstraint("risk_tier BETWEEN 0 AND 3", name="ck_mcp_tools_risk_tier"),
        CheckConstraint(
            "review_state IN ('pending', 'approved', 'rejected')",
            name="ck_mcp_tools_review_state",
        ),
        {"extend_existing": True},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    server_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("mcp_servers.id", ondelete="CASCADE"), nullable=False
    )
    server: Mapped[McpServer] = relationship(  # type: ignore[name-defined]  # noqa: F821
        lazy="select"
    )

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    search_text: Mapped[str | None] = mapped_column(String(300))
    unsupported_stdio: Mapped[bool | None] = query_expression()

    input_schema: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)
    metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)

    annotations_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)

    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    risk_tier: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    risk_tier_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approval_default: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    review_state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved", server_default="approved"
    )
    approved_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pending_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pending_definition: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    rejected_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    last_seen_at: Mapped[datetime | None] = mapped_column(nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
