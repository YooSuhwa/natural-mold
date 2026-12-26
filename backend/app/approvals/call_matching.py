from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.services.conversation_resume_redaction import REDACTED_PLACEHOLDER


def matches_visible(shown: Any, original: Any) -> bool:
    if shown == REDACTED_PLACEHOLDER:
        return True
    if isinstance(shown, Mapping):
        return (
            isinstance(original, Mapping)
            and shown.keys() == original.keys()
            and all(matches_visible(value, original[key]) for key, value in shown.items())
        )
    if isinstance(shown, list):
        return (
            isinstance(original, list)
            and len(shown) == len(original)
            and all(matches_visible(a, b) for a, b in zip(shown, original, strict=True))
        )
    if isinstance(shown, bool) or isinstance(original, bool):
        return shown is original
    return shown == original


def matching_positions(
    shown: Sequence[tuple[str, Any]], tool_calls: Sequence[Mapping[str, Any]]
) -> tuple[int, ...] | None:
    """An ordered match is unique exactly when its earliest and latest positions agree."""

    def match(index: int, name: str, args: Any) -> bool:
        call = tool_calls[index]
        return call.get("name") == name and "args" in call and matches_visible(args, call["args"])

    positions = []
    index = 0
    for name, args in shown:
        while index < len(tool_calls) and not match(index, name, args):
            index += 1
        if index == len(tool_calls):
            return None
        positions.append(index)
        index += 1
    index = len(tool_calls) - 1
    for pos, (name, args) in zip(reversed(positions), reversed(shown), strict=True):
        while index > pos:
            if match(index, name, args):
                return None
            index -= 1
        index -= 1
    return tuple(positions)
