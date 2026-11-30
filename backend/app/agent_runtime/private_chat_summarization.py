"""Summary handling for organization chats with bounded or disabled archive storage."""

from __future__ import annotations

import asyncio

from deepagents.backends import BackendProtocol
from deepagents.middleware.summarization import (
    SummarizationMiddleware,
    compute_summarization_defaults,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage

from app.agent_runtime.deepagents_private import _extract_data_url


class PolicyAwareSummarizer(SummarizationMiddleware):
    def _build_new_messages_with_path(
        self, summary: str, file_path: str | None
    ) -> list[AnyMessage]:
        # The SDK uses None for I/O failure. An empty path records deliberate suppression
        # without emitting its failure warning or advertising an invalid recovery location.
        return super()._build_new_messages_with_path(summary, file_path or None)


def summary_without_media(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Do not upload sidecars outside the retention boundary or decode their original bytes."""
    rewritten = []
    for msg in messages:
        blocks = msg.content_blocks
        if any(_extract_data_url(block) is not None for block in blocks):
            content = [
                {"type": "text", "text": "[Inline media omitted from summary]"}
                if _extract_data_url(block) is not None
                else block
                for block in blocks
            ]
            msg = msg.model_copy(update={"content": content})
        rewritten.append(msg)
    return rewritten


class NoArchiveSummarizer(PolicyAwareSummarizer):
    @property
    def name(self) -> str:
        return "SummarizationMiddleware"

    def _offload_inline_media(
        self, backend: BackendProtocol, messages: list[AnyMessage]
    ) -> tuple[list[AnyMessage], int]:
        return summary_without_media(messages), 0

    async def _aoffload_inline_media(
        self, backend: BackendProtocol, messages: list[AnyMessage]
    ) -> tuple[list[AnyMessage], int]:
        return await asyncio.to_thread(self._offload_inline_media, backend, messages)

    def _offload_to_backend(
        self, backend: BackendProtocol, messages: list[AnyMessage], session_id: str
    ) -> str:
        return ""

    async def _aoffload_to_backend(
        self, backend: BackendProtocol, messages: list[AnyMessage], session_id: str
    ) -> str:
        return ""


def private_chat_summarizer(model: BaseChatModel, backend: BackendProtocol) -> NoArchiveSummarizer:
    return NoArchiveSummarizer(
        model=model,
        backend=backend,
        trim_tokens_to_summarize=None,
        **compute_summarization_defaults(model),
    )
