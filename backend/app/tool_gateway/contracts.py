from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.tools.risk import ToolRiskMetadata

ExecutorKind = Literal["mcp", "http", "builtin", "workflow", "provider"]
Outcome = Literal["success", "tool_error", "refused", "timeout", "unknown"]


@dataclass(frozen=True, slots=True)
class ToolDescriptor:
    resource_key: str
    executor: ExecutorKind
    call_name: str
    aliases: tuple[str, ...]
    source_name: str
    description: str
    input_schema: Mapping[str, Any]
    definition_fingerprint: str
    destination_fingerprint: str
    risk: ToolRiskMetadata
    account_kind: Literal["none", "shared", "per_user", "provider"]
