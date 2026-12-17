"""Observe the human messages submitted to a model invocation and its accepted output."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any
from uuid import UUID

from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.callbacks import AsyncCallbackManager, BaseCallbackHandler, BaseCallbackManager
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.messages.block_translators.openai import convert_to_openai_image_block
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.runnables.config import patch_config, set_config_context
from langgraph.config import get_config


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def content_digest(content: str | list[Any]) -> str:
    """Hash the same blocks LangChain reports to on_chat_model_start.

    The model receives native image blocks, but the callback sees data URLs.
    Convert only the exact shape emitted by AttachmentInputMiddleware so extra
    fields, order, MIME type and image bytes still affect the receipt.
    """
    if isinstance(content, list):
        content = [
            convert_to_openai_image_block(block)
            if isinstance(block, dict)
            and block.get("type") == "image"
            and block.keys() == {"type", "base64", "mime_type"}
            else block
            for block in content
        ]
    return text_digest(json.dumps(content, sort_keys=True, ensure_ascii=False))


def delivered_text(content: Any) -> str | None:
    """The text a delivered input was sent with.

    The attachment middleware sends an input with attachments as content blocks: its own
    text first, then one block per attachment. Only that first text block is the input.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content:
        first = content[0]
        if isinstance(first, str):
            return first
        if isinstance(first, dict) and first.get("type") == "text":
            text = first.get("text")
            return text if isinstance(text, str) else None
    return None


class _ModelDelivery(BaseCallbackHandler):
    """Retain matches only for completed model calls whose output the graph uses."""

    run_inline = True

    def __init__(
        self,
        expected: Mapping[str, tuple[str, str]],
        validate_input: Callable[[str, HumanMessage, Sequence[BaseMessage]], bool] | None,
    ) -> None:
        self.expected = expected
        self.validate_input = validate_input
        self.started: dict[UUID, set[str]] = {}
        self.finished: dict[str, set[str]] = {}
        self.runs: dict[str, set[UUID]] = {}

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        found: set[str] = set()
        for sequence in messages:
            for message in sequence:
                entry = self.expected.get(message.id or "")
                if (
                    isinstance(message, HumanMessage)
                    and entry is not None
                    and (text := delivered_text(message.content)) is not None
                    and text_digest(text) == entry[1]
                    and (
                        self.validate_input is None
                        or self.validate_input(entry[0], message, sequence)
                    )
                ):
                    found.add(entry[0])
        self.started[run_id] = found

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        matched = self.started.pop(run_id, set())
        for batch in response.generations:
            for generation in batch:
                if isinstance(generation, ChatGeneration) and generation.message.id:
                    self.finished.setdefault(generation.message.id, set()).update(matched)
                    self.runs.setdefault(generation.message.id, set()).add(run_id)


async def observe_message_delivery(
    request: ModelRequest,
    handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    expected: Mapping[str, tuple[str, str]],
    *,
    physical_runs: dict[str, UUID] | None = None,
    validate_input: Callable[[str, HumanMessage, Sequence[BaseMessage]], bool] | None = None,
) -> tuple[ModelResponse, dict[str, set[str]]]:
    """Map returned model message IDs to the matching (receipt ID, text digest) inputs."""
    observer = _ModelDelivery(expected, validate_input)
    config = get_config()
    callbacks = config.get("callbacks")
    if isinstance(callbacks, BaseCallbackManager):
        updated = callbacks.copy()
    else:
        handlers = list(callbacks or [])
        updated = AsyncCallbackManager(handlers=handlers.copy(), inheritable_handlers=handlers)
    updated.add_handler(observer, inherit=True)
    with set_config_context(patch_config(config, callbacks=updated)) as ctx:
        response = await ctx.run(asyncio.ensure_future, handler(request))
    confirmed = {
        message.id: observer.finished[message.id]
        for message in response.result
        if message.id and observer.finished.get(message.id)
    }
    if physical_runs is not None:
        for key in confirmed:
            runs = observer.runs[key]
            if len(runs) == 1:
                physical_runs[key] = next(iter(runs))
    return response, confirmed
