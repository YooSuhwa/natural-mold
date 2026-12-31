from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.messages import BaseMessage

ATTACHMENT_REFS_KEY = "moldy_attachments"

MAX_IMAGES_PER_CALL = 8
MAX_TEXT_CHARS = 50_000
MAX_DESCRIPTION_INPUT_CHARS = 8200
"""For one image. A description may have 8,000 characters, and its address goes in front."""


_held: ContextVar[list[str] | None] = ContextVar("document_hold", default=None)


@contextmanager
def watch_document_hold() -> Iterator[list[str]]:
    errors: list[str] = []
    token = _held.set(errors)
    try:
        yield errors
    finally:
        _held.reset(token)


def note_document_hold(message: str) -> None:
    if (errors := _held.get()) is not None:
        errors.append(message)


@dataclass(frozen=True, slots=True)
class AttachmentFile:
    """A conversation attachment the run may read, resolved before the graph runs."""

    id: str
    filename: str
    mime_type: str
    path: Path
    digest: str | None = None
    superseded: bool = field(default=False, compare=False)


@dataclass(frozen=True, slots=True)
class AttachmentInputs:
    """What the attachment middleware of one run may read."""

    files: Mapping[str, AttachmentFile]
    supports_vision: bool | None
    describe_image: Callable[[Mapping[str, Any], str], Awaitable[str]] | None = None
    load: Callable[[Collection[str]], Awaitable[Mapping[str, AttachmentFile]]] | None = None

    receipt: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None
    render: Callable[[bytes, int], Awaitable[str]] | None = None
    recognize: Callable[[str, Path, str | None, int | None], Awaitable[dict[int, str]]] | None = (
        None
    )
    parse: Callable[[str, Path, str, str, str | None], Awaitable[str]] | None = None
    hold: Callable[[list[str], dict[str, str], dict[str, list[int]]], Awaitable[None]] | None = None
    skipped: frozenset[str] = frozenset()
    figure: Callable[[AttachmentFile, int, int], Awaitable[str]] | None = None
    sheet: Callable[[AttachmentFile, str, str], Awaitable[str]] | None = None
    working_tools: frozenset[str] = frozenset()
    """The tools for a working document that this chat has, from the first one it named on."""
    conversion_format: str | None = None
    propose_word_import: Callable[[str], Awaitable[str]] | None = None
    propose_conversion: Callable[[str], Awaitable[str]] | None = None
    propose_edit: Callable[[str, list[dict[str, str]]], Awaitable[str]] | None = None
    image_text: Callable[[AttachmentFile], Awaitable[str]] | None = None
    working_id: str | None = None
    propose_pdf: Callable[[str], Awaitable[str]] | None = None
    propose_sheet: Callable[[str, str], Awaitable[str]] | None = None
    propose_hangul_import: Callable[[str], Awaitable[str]] | None = None


def _refs_of(message: BaseMessage) -> list[Mapping[str, Any]]:
    if message.type != "human":
        return []
    refs = message.additional_kwargs.get(ATTACHMENT_REFS_KEY)
    if not isinstance(refs, list):
        return []
    return [ref for ref in refs if isinstance(ref, Mapping) and isinstance(ref.get("id"), str)]


def attachment_question(content: Any) -> str:
    """Only the text submitted with this attachment can reach its auxiliary model."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ).strip()
    return ""
