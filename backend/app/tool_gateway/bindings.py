from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from app.tool_gateway.names import (
    CALL_NAME,
    RESERVED_TOOL_NAMES,
    call_name,
    legacy_tool_name,
    opaque_server_id,
    qualified_mcp_name,
)


@dataclass(frozen=True, slots=True)
class Binding:
    id: UUID
    name: str
    definition: str
    server_id: UUID | None = None
    server_name: str = ""

    @property
    def key(self) -> str:
        return f"mcp:{self.id}" if self.server_id else f"tool:{self.id}"

    @property
    def builtin(self) -> bool:
        return self.definition.startswith("builtin:")

    @property
    def builtin_name(self) -> str:
        if self.definition == "builtin:e2e_scripted_search":
            return "tavily_search"
        return self.definition.removeprefix("builtin:")

    def historical_names(self, duplicates: set[str]) -> tuple[str, ...]:
        if self.builtin:
            return (self.builtin_name,)
        if not self.server_id:
            return (legacy_tool_name(self.name, fallback=self.definition),)
        if self.name not in duplicates:
            return (self.name,)
        lease_server = opaque_server_id(f"server_id\0{self.server_id}")
        return (
            qualified_mcp_name(self.server_name, str(self.server_id), self.name),
            f"{lease_server}_{self.name}",
        )


@dataclass(frozen=True, slots=True)
class AssignedName:
    call_name: str
    aliases: tuple[str, ...] = ()


def reserved_names(
    call: str, aliases: Iterable[str], source: str | None, definition: str | None
) -> set[str]:
    """A displaced old name cannot be reassigned, even if it was too ambiguous to alias."""
    used = {call, *aliases}
    if source is not None and definition and not definition.startswith("builtin:"):
        used.add(source if definition == "mcp" else legacy_tool_name(source, fallback=definition))
    return used


def allocate(
    bindings: Iterable[Binding], *, taken: Iterable[str] = (), backfill: bool = False
) -> dict[str, AssignedName]:
    """Allocate only missing links, keeping all unambiguous historical names free first."""
    pending = list(bindings)
    used = RESERVED_TOOL_NAMES.union(taken)
    result: dict[str, AssignedName] = {}
    counts = Counter(row.name for row in pending if backfill and row.server_id)
    duplicates = {name for name, count in counts.items() if count > 1}
    old = {row.key: row.historical_names(duplicates) for row in pending}
    owners = Counter(name for names in old.values() for name in names)
    for row in pending:
        if row.builtin:
            canonical = row.builtin_name
            result[row.key] = AssignedName(canonical)
            used = used.union({canonical})
    unavailable = set(used) | {name for name, count in owners.items() if backfill or count > 1}
    for row in sorted(pending, key=lambda item: (not CALL_NAME.fullmatch(item.name), item.key)):
        if row.key in result:
            continue
        previous = old[row.key] if backfill else ()
        valid = [n for n in previous if owners[n] == 1 and n not in used]
        if previous and previous[0] in valid and CALL_NAME.fullmatch(previous[0]):
            name = previous[0]
        else:
            kind = "mcp" if row.server_id else "http"
            name = call_name(row.name, kind, row.key, unavailable)
        result[row.key] = AssignedName(name, tuple(n for n in valid if n != name))
        unavailable.add(name)
    return result
