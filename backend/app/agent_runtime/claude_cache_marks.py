"""Where a request to a Claude model is cached: four marks, which is as many as one may have.

The last tool, the part of the system text that every chat shares, the end of the request before
this one, and the end of this one. The mark in the middle finds the cache of the request before
however much a turn has added since: Claude looks back twenty blocks at most.

``runtime.prompt_layers`` sets them for Anthropic's own connection. For a route in the OpenAI
form they go on the finished request: LangChain drops the mark of a tool result and does not
read one from a tool, and LiteLLM reads a tool's mark beside ``function``, not inside it.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final

from app.agent_runtime.runtime.instructions import split_layers

MARK: Final = {"cache_control": {"type": "ephemeral"}}
NOTICE_NAME: Final = "moldy_repeated_steps"
"""The one text that ends a request and is not in the next one, so a mark on it is wasted."""
_ASKED_ONCE: ContextVar[bool] = ContextVar("claude_asked_once", default=False)


@contextmanager
def asked_once() -> Iterator[None]:
    """No request goes on from the messages of this one. Its tools and rules keep their marks,
    because the next call of the same kind sends them again."""
    previous = _ASKED_ONCE.set(True)
    try:
        yield
    finally:
        _ASKED_ONCE.reset(previous)


def text_blocks(content: Any) -> list[Any]:
    """One shape for a text whether or not it has a mark, and no mark of anyone else."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content.strip() else []
    return [
        {"type": "text", "text": block}
        if isinstance(block, str)
        else {key: value for key, value in block.items() if key != "cache_control"}
        for block in content or ()
    ]


def system_layers(content: Any) -> list[Any]:
    """The system text with a mark behind what every chat shares, or behind all of it."""
    layers: list[Any] = []
    shared = None
    for block in text_blocks(content):
        first, *chat = split_layers(str(block.get("text") or ""))
        layers += [{**block, "text": part} for part in (first, *chat)]
        if chat:
            shared = len(layers) - 2
    if layers:
        at = len(layers) - 1 if shared is None else shared
        layers[at] = {**layers[at], **MARK}
    return layers


def marked_ends(turns: Sequence[list[Any] | None], kinds: Collection[str]) -> dict[int, list[Any]]:
    """The blocks to send instead for the message that ends this request and for the one that
    ended the request before. ``None`` is an answer of the model, ``[]`` cannot take a mark."""
    marked: dict[int, list[Any]] = {}

    def mark(before: int) -> None:
        for at in range(before - 1, -1, -1):
            blocks = turns[at] or []
            for index in range(len(blocks) - 1, -1, -1):
                block = blocks[index]
                kind = block.get("type")
                if kind in kinds and (kind != "text" or block["text"].strip()):
                    marked[at] = [*blocks[:index], {**block, **MARK}, *blocks[index + 1 :]]
                    return

    mark(len(turns))
    mark(max((at for at, blocks in enumerate(turns) if blocks is None), default=0))
    return marked


def _told(message: Mapping[str, Any]) -> list[Any] | None:
    if message["role"] == "assistant":
        return None
    if message["role"] == "system" or message.get("name") == NOTICE_NAME:
        return []
    return text_blocks(message.get("content"))


def marked_request(payload: dict[str, Any]) -> dict[str, Any]:
    """An OpenAI-form request with its marks. One without tools and without a chat's own part is
    a short helper call, such as a title, that is not asked again."""
    first, *rest = payload.get("messages") or [{}]
    if first.get("role") != "system":
        return payload
    layers = system_layers(first["content"])
    tools = payload.get("tools")
    if not layers or not (tools or len(layers) > 1):
        return payload
    turns = [] if _ASKED_ONCE.get() else [_told(message) for message in rest]
    sent = {at: blocks for at, blocks in enumerate(turns) if blocks} | marked_ends(turns, {"text"})
    marked = {
        **payload,
        "messages": [
            {**first, "content": layers},
            *(
                {**message, "content": sent[at]} if at in sent else message
                for at, message in enumerate(rest)
            ),
        ],
    }
    if tools:
        marked["tools"] = [*tools[:-1], {**tools[-1], **MARK}]
    return marked


def _count_writes(message: Any, raw: Any) -> None:
    """LiteLLM reports what a mark wrote beside the prompt tokens, which already hold it, and
    LangChain reads only the place where OpenRouter reports it."""
    usage = getattr(message, "usage_metadata", None)
    written = raw.get("cache_creation_input_tokens") if isinstance(raw, Mapping) else None
    if usage and type(written) is int and written > 0:
        details = usage.get("input_token_details") or {}
        if not details.get("cache_creation"):
            usage["input_token_details"] = {**details, "cache_creation": written}


class ClaudeCacheMarks:
    """Mixed into the OpenAI-form clients that can serve a Claude model."""

    def _get_request_payload(self, input_: Any, **kwargs: Any) -> dict[str, Any]:
        payload = super()._get_request_payload(input_, **kwargs)  # type: ignore[misc]
        return marked_request(payload) if "claude" in str(payload.get("model")).lower() else payload

    def _convert_chunk_to_generation_chunk(self, chunk: dict[str, Any], *args: Any) -> Any:
        generation = super()._convert_chunk_to_generation_chunk(chunk, *args)  # type: ignore[misc]
        if generation:
            _count_writes(generation.message, chunk.get("usage"))
        return generation

    def _create_chat_result(self, *args: Any, **kwargs: Any) -> Any:
        result = super()._create_chat_result(*args, **kwargs)  # type: ignore[misc]
        for generation in result.generations:
            _count_writes(generation.message, (result.llm_output or {}).get("token_usage"))
        return result


__all__ = [
    "MARK",
    "NOTICE_NAME",
    "ClaudeCacheMarks",
    "asked_once",
    "marked_ends",
    "marked_request",
    "system_layers",
    "text_blocks",
]
