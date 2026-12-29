"""Claude gets the thinking of an answer back only behind the content it was written after.

Claude binds a thinking block to the tools, the system text and the messages before it, and to
the thinking before it. Newer models refuse a request in which one of these changed. Each
answer therefore keeps a digest of what it was written after, and an answer whose digest no
longer fits is sent without its thinking. The stored chat does not change: the digest stays in
the ``response_metadata`` of the stored answer, which no model and no screen is sent.

A streamed answer is stored in LangChain's own form, which calls thinking ``reasoning``. The
library's version is part of the digest, as another one can write the same chat differently.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from dataclasses import replace
from importlib.metadata import version
from typing import Any, Final

from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.schemas.conversation_graph_input import THINKING_PREFIX

_THINKING: Final = frozenset({"thinking", "redacted_thinking", "reasoning"})
_WRITER: Final = f"langchain-anthropic {version('langchain-anthropic')}"


def _is_thinking(block: Any) -> bool:
    if isinstance(block, dict) and block.get("type") == "non_standard":
        block = block.get("value")
    return isinstance(block, dict) and block.get("type") in _THINKING


def _blocks(content: Any) -> list[Any]:
    return [{"type": "text", "text": content}] if isinstance(content, str) else list(content)


def _said(blocks: Iterable[Any]) -> list[Any]:
    return [block for block in blocks if not _is_thinking(block)]


def thinks(message: Any) -> bool:
    return isinstance(message, AIMessage) and any(map(_is_thinking, _blocks(message.content)))


def _unmarked(value: Any) -> Any:
    """Cache marks only say what to store."""
    if isinstance(value, dict):
        return {key: _unmarked(item) for key, item in value.items() if key != "cache_control"}
    return [_unmarked(item) for item in value] if isinstance(value, list | tuple) else value


def _bytes(value: Any) -> bytes:
    text = json.dumps(_unmarked(value), ensure_ascii=False, sort_keys=True, default=str)
    return text.encode("utf-8", "surrogatepass") + b"\n"


def _sent(message: AnyMessage) -> list[Any]:
    calls = message.tool_calls if isinstance(message, AIMessage) else []
    result = [message.tool_call_id, message.status] if isinstance(message, ToolMessage) else []
    return [message.type, _said(_blocks(message.content)), calls, result]


def _digest(before: str, message: AIMessage) -> str:
    """The digest of an answer: also what it said itself before its last thinking."""
    blocks = _blocks(message.content)
    last = max(at for at, block in enumerate(blocks) if _is_thinking(block))
    return hashlib.sha256(before.encode() + _bytes(_said(blocks[:last]))).hexdigest()


def _prefixes(request: ModelRequest) -> Iterator[str]:
    """What stands before each message, and at last what stands before the next answer."""
    tools = [
        tool
        if isinstance(tool, dict)
        else [convert_to_openai_tool(tool), getattr(tool, "extras", None) or {}]
        for tool in request.tools
    ]
    system = _blocks(request.system_message.content) if request.system_message else []
    running = hashlib.sha256(_bytes([_WRITER, tools, system]))
    for message in request.messages:
        yield running.hexdigest()
        running.update(_bytes(_sent(message)))
    yield running.hexdigest()


def _stamp(message: AnyMessage) -> tuple[str | None, str | None]:
    """The digest of an answer and the one of the thinking that was sent before it."""
    stamp = message.response_metadata.get(THINKING_PREFIX)
    return (stamp.get("own"), stamp.get("after")) if isinstance(stamp, dict) else (None, None)


def _unbroken(request: ModelRequest) -> set[int]:
    """The newest answer that still fits and every answer whose thinking it was written after."""
    fits: dict[str, tuple[int, str | None]] = {}
    newest: str | None = None
    for at, (message, before) in enumerate(zip(request.messages, _prefixes(request), strict=False)):
        if not isinstance(message, AIMessage) or not thinks(message):
            continue
        own, after = _stamp(message)
        if own and own == _digest(before, message) and (after is None or after in fits):
            fits[own] = at, after
            newest = own
    kept: set[int] = set()
    while newest is not None:
        at, newest = fits[newest]
        kept.add(at)
    return kept


def _is_claude(request: ModelRequest) -> bool:
    return getattr(request.model, "_llm_type", None) == "anthropic-chat"


def with_fitting_thinking(request: ModelRequest) -> ModelRequest:
    if not _is_claude(request) or not any(map(thinks, request.messages)):
        return request
    kept = _unbroken(request)
    messages = [
        message.model_copy(update={"content": _said(_blocks(message.content))})
        if at not in kept and thinks(message)
        else message
        for at, message in enumerate(request.messages)
    ]
    return request.override(messages=messages)


def stamped(response: ModelResponse, request: ModelRequest) -> ModelResponse:
    """``response`` with its digest, in a part of the message that no model is sent.

    ``request`` is the one that ``with_fitting_thinking`` returned.
    """
    if not _is_claude(request) or not any(map(thinks, response.result)):
        return response
    *_, before = _prefixes(request)
    after = next((_stamp(item)[0] for item in reversed(request.messages) if thinks(item)), None)

    def kept(message: BaseMessage) -> BaseMessage:
        if not isinstance(message, AIMessage) or not thinks(message):
            return message
        stamp = {"own": _digest(before, message), "after": after}
        metadata = {**message.response_metadata, THINKING_PREFIX: stamp}
        return message.model_copy(update={"response_metadata": metadata})

    return replace(response, result=[kept(message) for message in response.result])


__all__ = ["stamped", "thinks", "with_fitting_thinking"]
