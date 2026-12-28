"""How much one server may list. Screens read every tool stored for a server in full."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from typing import Any, Final

MOST_TOOLS: Final = 5_000
MOST_TEXT: Final = 2_000_000
MOST_SCHEMA: Final = 10_000_000


class ToolsTooLarge(Exception):
    reason: Final = "tools_too_large"


def room(name: str, description: str | None, rest: Any) -> Counter[str]:
    """What one tool takes: its name and description, and the rest of its definition."""
    return Counter(
        tools=1,
        text=len(name) + len(description or ""),
        schema=len(json.dumps(rest, ensure_ascii=False, default=str)),
    )


def check(total: Counter[str], before: Counter[str] | None = None) -> None:
    """Refuse more than one server may have, unless it had that much ``before``."""
    had = before or Counter()
    most = {"tools": MOST_TOOLS, "text": MOST_TEXT, "schema": MOST_SCHEMA}
    if any(total[kind] > max(limit, had[kind]) for kind, limit in most.items()):
        raise ToolsTooLarge("The server's tools are too many or their descriptions too long")


def check_size(tools: Iterable[tuple[str, str | None, Any]]) -> None:
    """Refuse a list of tools, each with what ``room`` counts, that one server may not have."""
    total: Counter[str] = Counter()
    for tool in tools:
        total += room(*tool)
        check(total)
