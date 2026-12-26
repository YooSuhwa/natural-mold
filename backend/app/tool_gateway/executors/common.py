from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, Literal

from app.tool_gateway.contracts import ExecutorKind, ToolDescriptor
from app.tools.risk import ToolRiskMetadata


def fingerprint(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def descriptor(
    kind: ExecutorKind,
    *,
    key: str,
    name: str,
    source: str,
    description: str,
    schema: Mapping[str, Any],
    risk: ToolRiskMetadata,
    aliases: tuple[str, ...] = (),
    account_kind: Literal["none", "per_user", "shared", "provider"] = "none",
    destination: Any = None,
    definition: Any = None,
) -> ToolDescriptor:
    endpoint = fingerprint([source, destination])
    return ToolDescriptor(
        resource_key=key,
        executor=kind,
        call_name=name,
        aliases=aliases,
        source_name=source,
        description=description,
        input_schema=schema,
        definition_fingerprint=fingerprint([source, description, schema, definition, endpoint]),
        destination_fingerprint=endpoint,
        risk=risk,
        account_kind=account_kind,
    )
