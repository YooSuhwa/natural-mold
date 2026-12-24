"""Whether a finished model answer can be used, shared by the policies that ask again."""

from __future__ import annotations

from typing import Any, Final

from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage

from app.guardrails.history import is_block_notice

_LIMIT_REASONS: Final = frozenset(
    {
        "length",
        "max_tokens",
        "MAX_TOKENS",
        "max_output_tokens",
        "model_context_window_exceeded",
    }
)


class OutputLimitError(RuntimeError):
    """The output limit ended the answer before the model returned anything usable."""

    code = "output_truncated"

    def __init__(self) -> None:
        super().__init__(
            "모델의 출력 한도에 걸려 답변을 끝내지 못했습니다. "
            "더 짧게 답해 달라고 하거나 요청을 나눠서 다시 보내 주세요."
        )


def hit_output_limit(message: Any) -> bool:
    return limit_in_metadata(getattr(message, "response_metadata", None) or {})


def limit_in_metadata(metadata: Any) -> bool:
    """Only OpenAI's Responses API, which codex and pro models use, tells it as a detail."""
    details = metadata.get("incomplete_details") or {}
    reasons = (metadata.get("finish_reason"), metadata.get("stop_reason"), details.get("reason"))
    return any(reason in _LIMIT_REASONS for reason in reasons)


def has_cut_tool_call(message: Any) -> bool:
    """A call cut at the output limit can still parse, only with values missing: never run it."""
    return hit_output_limit(message) and bool(
        getattr(message, "tool_calls", None) or getattr(message, "invalid_tool_calls", None)
    )


def skipped_tool(response: ModelResponse[Any] | AIMessage, name: str | None = None) -> bool:
    """The model did not call the tool ``name``, or any tool when no name is given.

    A gateway can ignore ``tool_choice`` without an error.
    """
    messages = [response] if isinstance(response, AIMessage) else response.result
    return not any(
        is_block_notice(message)
        or any(name in (None, call["name"]) for call in getattr(message, "tool_calls", None) or ())
        for message in messages
    )


def with_instruction(request: ModelRequest, text: str) -> ModelRequest:
    """The request with one more line in its system message.

    Asked the same thing again, a model that ignored ``tool_choice`` ignores it again.
    """
    prior = request.system_message
    if prior is None:
        system = SystemMessage(content=text)
    elif isinstance(prior.content, str):
        system = prior.model_copy(update={"content": f"{prior.content}\n{text}"})
    else:
        block = {"type": "text", "text": text}
        system = prior.model_copy(update={"content": [*prior.content, block]})
    return request.override(system_message=system)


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
