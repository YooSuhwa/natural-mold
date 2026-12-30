"""Send ``auto`` to the Claude models that answer a forced tool with a 400 error."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

CLAUDE_VERSION: Final = re.compile(
    r"(?:claude(?:[-_ ][a-z]+)?|(?<![a-z\d])(?:opus|sonnet|haiku|fable|mythos))"
    r"[-_ ]?(\d+)(?:[-_ .](\d{1,2}))?(?![\da-uw-z])"
)
CLAUDE_CURRENT: Final = re.compile(
    r"claude[-_ ](?!instant|v\d)[a-z]+|claude\D*$"
    r"|(?<![^/])(?:opus|sonnet|haiku|fable|mythos)"
    r"(?:[-_ :](?:latest|preview|thinking|1m))*(?:\[1m\])?$"
)


def supports_forced_tool(model_name: str) -> bool:
    """Whether the model takes a ``tool_choice`` that forces a tool.

    Claude Fable and Mythos from 5.1 and Claude Opus and Sonnet from 5.5 take only ``auto`` and
    ``none``, whatever the thinking setting; no Opus or Sonnet lies between 5 and 5.5. A Claude
    name without a version is an alias of the current model.
    """
    name = model_name.lower()
    if "haiku" in name:
        return True
    version = CLAUDE_VERSION.search(name)
    if version is None:
        return not CLAUDE_CURRENT.search(name)
    return (int(version[1]), int(version[2] or 0)) < (5, 1)


def _forced(choice: Any) -> bool:
    if isinstance(choice, Mapping):
        choice = choice.get("type")
    return choice not in (None, False, "auto", "none")


class OptionalToolChoice:
    """Mixed into every chat client that can serve a Claude model.

    Whoever forces a tool asks again when it was not called, so the change is made here alone.
    """

    def bind_tools(self, tools: Any, *, tool_choice: Any = None, **kwargs: Any) -> Any:
        name = str(getattr(self, "model_name", None) or getattr(self, "model", ""))
        if _forced(tool_choice) and not supports_forced_tool(name):
            tool_choice = "auto"
        return super().bind_tools(tools, tool_choice=tool_choice, **kwargs)  # type: ignore[misc]


__all__ = ["CLAUDE_CURRENT", "CLAUDE_VERSION", "OptionalToolChoice", "supports_forced_tool"]
