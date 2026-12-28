"""Tool approval API shapes (approval-modes-plan 3.5)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agent_runtime.runtime_policy import ToolApprovalToolV1


class ToolApprovalCell(BaseModel):
    path: str
    kind: str
    layer: str
    reason: str
    delivery: str
    rule: dict[str, Any] | None = None
    only_changes: bool = False
    """An ask that leaves new files out (``app/approvals/file_changes.py``)."""


class ToolApprovalTool(BaseModel):
    key: str
    name: str
    label: str | None = None
    source: str | None = None
    level: str
    available: bool
    restriction: str | None = None
    locked: bool
    allowed_modes: list[str] | None = None
    grantable: bool
    cells: list[ToolApprovalCell]


class ToolApprovalPart(BaseModel):
    """A skill (run through ``execute_in_skill``) or a child agent (reached through ``task``)."""

    key: str
    name: str
    kind: Literal["skill", "agent"]
    level: str | None = None
    available: bool
    restriction: str | None = None
    locked: bool
    allowed_modes: list[str] | None = None
    cells: list[ToolApprovalCell]


class ToolApprovalView(BaseModel):
    """The agent's settings, the company cap and the effective table ("실제 적용")."""

    revision: int
    source: str
    settings: dict[str, Any] | None
    unresolved: list[str] = []
    company_actions: dict[str, str]
    company_always_ask: list[str]
    tools: list[ToolApprovalTool]
    parts: list[ToolApprovalPart] = []


class ApprovalDefaultUpdate(BaseModel):
    """A tool's (or MCP server's) own approval default; ``null`` clears it."""

    model_config = ConfigDict(extra="forbid")

    default: ToolApprovalToolV1 | None

    def stored(self) -> dict[str, Any] | None:
        return self.default.model_dump(mode="json", exclude_none=True) if self.default else None


def default_change(before: dict[str, Any] | None, after: dict[str, Any] | None) -> dict[str, Any]:
    """Audit metadata of a default change: the modes, never the rule's values."""
    return {
        "before": (before or {}).get("mode"),
        "after": (after or {}).get("mode"),
    }


class ToolGrantCreate(BaseModel):
    tool: str = Field(min_length=1, max_length=128)


class ToolGrantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tool_name: str
    created_at: datetime


class ApprovalChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=128)
    mode: Literal["never", "always", "when", "auto", "ask_all"] | None
    rule: dict[str, Any] | None = None


class ApprovalPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    changes: list[ApprovalChange] = Field(min_length=1, max_length=256)
