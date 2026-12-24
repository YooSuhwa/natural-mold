"""Whether a finished model answer can be used, shared by the policies that ask again."""

from __future__ import annotations

from typing import Any, Final

from langchain.agents.middleware import ModelResponse
from langchain_core.messages import AIMessage

_LIMIT_REASONS: Final = frozenset({"length", "max_tokens", "MAX_TOKENS"})


class OutputLimitError(RuntimeError):
    """The output limit ended the answer before the model returned anything usable."""

    def __init__(self) -> None:
        super().__init__("Model reached its output limit without returning an answer")


def hit_output_limit(message: Any) -> bool:
    metadata = getattr(message, "response_metadata", None) or {}
    return (metadata.get("finish_reason") or metadata.get("stop_reason")) in _LIMIT_REASONS


def has_cut_tool_call(message: Any) -> bool:
    """A call cut at the output limit can still parse, only with values missing: never run it."""
    return hit_output_limit(message) and bool(
        getattr(message, "tool_calls", None) or getattr(message, "invalid_tool_calls", None)
    )


def has_visible_ai_content(response: ModelResponse[Any] | AIMessage) -> bool:
    """Text or whole tool calls; text before a cut call does not make the answer usable."""
    messages = [response] if isinstance(response, AIMessage) else list(response.result)
    for message in messages:
        if getattr(message, "type", None) != "ai":
            continue
        if has_cut_tool_call(message):
            return False
        if getattr(message, "tool_calls", None):
            return True
        content = getattr(message, "content", None)
        if isinstance(content, str):
            if content.strip():
                return True
            continue
        if isinstance(content, list):
            for block in content:
                if isinstance(block, str) and block.strip():
                    return True
                if isinstance(block, dict) and str(block.get("text") or "").strip():
                    return True
    return False
