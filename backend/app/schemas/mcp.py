"""Pydantic schemas for the MCP server / MCP tool API."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.mcp_server import STATUSES, TRANSPORTS
from app.schemas.credential_binding import CredentialMode
from app.schemas.timestamp import UtcDatetime

Transport = Literal["stdio", "sse", "streamable_http"]
Status = Literal["unknown", "connected", "auth_needed", "unreachable", "disabled"]

assert set(TRANSPORTS) == {"stdio", "sse", "streamable_http"}  # noqa: S101 — import-time consistency check
assert set(STATUSES) == {  # noqa: S101 — import-time consistency check
    "unknown",
    "connected",
    "auth_needed",
    "unreachable",
    "disabled",
}


# ---- McpServer -------------------------------------------------------------


class McpServerCreate(BaseModel):
    name: str
    description: str | None = None
    transport: Transport
    url: str | None = None
    command: str | None = None
    args: list[Any] = Field(default_factory=list)
    env_vars: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)
    credential_id: uuid.UUID | None = None


class McpServerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    transport: Transport | None = None
    url: str | None = None
    command: str | None = None
    args: list[Any] | None = None
    env_vars: dict[str, Any] | None = None
    headers: dict[str, Any] | None = None
    credential_id: uuid.UUID | None = None
    status: Status | None = None


class McpToolPendingVersion(BaseModel):
    """A tool definition waiting for a server manager's review (app.mcp.review)."""

    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    annotations: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    fingerprint: str


class McpToolResponse(BaseModel):
    id: uuid.UUID
    server_id: uuid.UUID
    name: str
    description: str | None = None
    input_schema: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    # D11: ``pending`` tools are hidden from agents until approved; an approved tool with
    # ``pending_version`` keeps its approved definition until the change is reviewed.
    review_state: Literal["pending", "approved", "rejected"] = "approved"
    pending_version: McpToolPendingVersion | None = None
    reviewed_at: UtcDatetime | None = None
    # The tool's own approval default (``{"mode", "rule"}``); none follows the server's.
    approval_default: dict[str, Any] | None = None
    last_seen_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class McpToolReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
    # The version the manager looked at; a newer one arriving in between is a conflict.
    fingerprint: str = Field(min_length=64, max_length=64)


class McpToolBlockCreate(BaseModel):
    """Keep one person or team from this tool (tool-governance-plan 3.6)."""

    model_config = ConfigDict(extra="forbid")

    principal_type: Literal["user", "group"]
    principal_id: uuid.UUID


class McpToolBlockView(BaseModel):
    grant_id: uuid.UUID
    principal_type: Literal["user", "group"]
    principal_id: uuid.UUID
    display_name: str | None = None
    member_count: int | None = None
    granted_by: uuid.UUID | None = None
    granted_at: UtcDatetime


class McpToolBlockList(BaseModel):
    items: list[McpToolBlockView]


class McpServerResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    description: str | None = None
    transport: str
    url: str | None = None
    command: str | None = None
    args: list[Any] = Field(default_factory=list)
    env_vars: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)
    credential_id: uuid.UUID | None = None
    credential_mode: CredentialMode = "none"
    credential_definition_key: str | None = None
    status: str
    last_pinged_at: UtcDatetime | None = None
    last_tool_count: int | None = None
    last_error: str | None = None
    is_system: bool = False
    health_status: str | None = None
    health_polled_at: UtcDatetime | None = None
    health_message: str | None = None
    # The approval default of every tool of this server that sets none of its own.
    approval_default: dict[str, Any] | None = None
    # ``pending``/``rejected``: waits for an administrator; agents cannot use it (3.7).
    registration_state: Literal["approved", "pending", "rejected"] = "approved"
    created_at: UtcDatetime
    updated_at: UtcDatetime


class McpServerDetailResponse(McpServerResponse):
    tools: list[McpToolResponse] = Field(default_factory=list)


class McpTestResponse(BaseModel):
    success: bool
    status: str
    server_info: dict[str, Any] = Field(default_factory=dict)
    tool_count: int = 0
    error: str | None = None


class McpDiscoverResponse(BaseModel):
    success: bool
    status: str
    tools: list[McpToolResponse] = Field(default_factory=list)
    error: str | None = None


# ---- Probe (preview without persistence) -----------------------------------


class McpProbeRequest(BaseModel):
    """Body for ``POST /api/mcp-servers/probe``.

    Connects to an MCP server and lists its tools without persisting anything.
    Used by the wizard's Step 3 to preview tools before the user commits with
    [Add]. Either provide manual fields or a ``registry_key`` to hydrate from
    the curated catalog.
    """

    transport: Transport | None = None
    url: str | None = None
    command: str | None = None
    headers: dict[str, Any] = Field(default_factory=dict)
    credential_id: uuid.UUID | None = None
    registry_key: str | None = None


class McpProbeTool(BaseModel):
    name: str
    description: str | None = None
    input_schema: dict[str, Any] = Field(default_factory=dict)


class McpProbeResponse(BaseModel):
    success: bool
    server_info: dict[str, Any] = Field(default_factory=dict)
    tools: list[McpProbeTool] = Field(default_factory=list)
    error: str | None = None


class McpToolWithServerResponse(BaseModel):
    """Flat row used by the unified agent Tools picker — embeds the parent
    server's id/name so the UI can group / label without an extra fetch."""

    id: uuid.UUID
    name: str
    description: str | None = None
    enabled: bool
    server_id: uuid.UUID
    server_name: str


# ---- Registry (curated catalog) --------------------------------------------


class McpRegistryEntry(BaseModel):
    """A single entry from ``app/data/mcp_server_registry.json``."""

    key: str
    display_name: str
    description: str | None = None
    icon_id: str | None = None
    transport: Transport
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env_vars: dict[str, str] = Field(default_factory=dict)
    credential_definition_key: str | None = None
    documentation_url: str | None = None


# ---- Import / Export ------------------------------------------------------


class McpImportEntry(BaseModel):
    """One entry inside ``mcpServers`` map.

    Matches Claude Desktop's ``claude_desktop_config.json`` shape — when
    ``transport`` is omitted, ``stdio`` is inferred from ``command`` /
    ``args``. ``url`` + ``transport`` (``sse`` / ``streamable_http``) is the
    Moldy extension for network-bound servers; ``credential_id`` lets the
    caller bind a previously stored credential by id.
    """

    # Inferred to ``stdio`` when missing and ``command`` is present.
    transport: Transport | None = None
    command: str | None = None
    args: list[Any] = Field(default_factory=list)
    env: dict[str, Any] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, Any] = Field(default_factory=dict)
    credential_id: uuid.UUID | None = None
    description: str | None = None


class McpImportRequest(BaseModel):
    """Body for ``POST /api/mcp-servers/import``."""

    mcpServers: dict[str, McpImportEntry] = Field(default_factory=dict)  # noqa: N815 — Claude Desktop JSON shape
    overwrite: bool = False


class McpImportError(BaseModel):
    name: str
    reason: str


class McpImportResult(BaseModel):
    created: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[McpImportError] = Field(default_factory=list)


class McpExportEntry(BaseModel):
    """A single entry in the export payload — credentials are referenced
    by id only (the secret payload itself is never exported)."""

    transport: str
    command: str | None = None
    args: list[Any] = Field(default_factory=list)
    env: dict[str, Any] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, Any] = Field(default_factory=dict)
    credential_id: uuid.UUID | None = None
    description: str | None = None


class McpExportResponse(BaseModel):
    mcpServers: dict[str, McpExportEntry] = Field(default_factory=dict)  # noqa: N815 — Claude Desktop JSON shape


class McpServerCreateFromRegistry(BaseModel):
    """Body for ``POST /api/mcp-servers/from-registry``.

    Hydrates a :class:`McpServer` row from a registry entry. ``name`` lets
    the user override the display name (defaults to the registry's
    ``display_name`` when omitted on the client side); ``credential_id`` is
    optional — users can register the server first and bind a credential
    later via PATCH.
    """

    registry_key: str
    name: str
    credential_id: uuid.UUID | None = None
