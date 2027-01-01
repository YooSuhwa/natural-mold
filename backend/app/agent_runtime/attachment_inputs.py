"""Chat attachments as model input (feature plan v2 1A).

The user's HumanMessage carries only light references in
``additional_kwargs["moldy_attachments"]`` (id, name, mime, form). The checkpoint
therefore never stores file bytes. ``AttachmentInputMiddleware`` expands the
references into content blocks for each model call:

- ``image``: a standard base64 image block, when the run's model supports vision;
- ``text``: the decoded text (``text/*`` and JSON), capped;
- ``pdf``: page text and available local OCR results, capped the same way.
  The model can request a rendered page if visual input is enabled;
- anything else, or an image for a model without vision: a short text note, so
  the model can tell the user what it could not see.

The form is decided once per run from the mime type and the run's model
(``attachment_form``) and recorded on the run. Each model call re-validates it:
the row must still belong to this conversation, the file must exist, and an
image is only sent while the current model still supports vision.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
from collections.abc import Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, NotRequired

from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest
from langchain.agents.middleware.types import (
    ExtendedModelResponse,
    ModelResponse,
    PrivateStateAttr,
)
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage
from langgraph.types import Command, Overwrite

from app.agent_runtime.attachment_contract import (
    ATTACHMENT_REFS_KEY as ATTACHMENT_REFS_KEY,
)
from app.agent_runtime.attachment_contract import (
    MAX_DESCRIPTION_INPUT_CHARS as MAX_DESCRIPTION_INPUT_CHARS,
)
from app.agent_runtime.attachment_contract import (
    MAX_IMAGES_PER_CALL as MAX_IMAGES_PER_CALL,
)
from app.agent_runtime.attachment_contract import (
    MAX_TEXT_CHARS as MAX_TEXT_CHARS,
)
from app.agent_runtime.attachment_contract import (
    AttachmentFile as AttachmentFile,
)
from app.agent_runtime.attachment_contract import (
    AttachmentInputs as AttachmentInputs,
)
from app.agent_runtime.attachment_contract import (
    _refs_of,
    note_document_hold,
)
from app.agent_runtime.attachment_contract import (
    attachment_question as attachment_question,
)
from app.agent_runtime.document_tools import (
    OCR_FAILURES,
    DocumentTools,
    answer_sources,
    branch_messages,
    images_to_leave,
    model_input_window,
    newest_question,
    requested_page,
    verify_citations,
)
from app.agent_runtime.model_input_receipt import content_digest
from app.config import settings
from app.schemas.conversation_graph_input import LEFT_OUT_FILES_CHANNEL, STEER_INPUT_MARKER
from app.storage.document_formats import DOCUMENT_MIMES, PdfPages

logger = logging.getLogger(__name__)

STEER_ATTACHMENT_PROJECTION = "moldy_steer_attachment_projection"
FORK_APPEND_COUNT = "_moldy_attachment_append_count"

AttachmentForm = Literal[
    "image", "image_no_vision", "image_description", "text", "pdf", "document", "unsupported"
]

MAX_IMAGE_BYTES = 3_750_000
MAX_IMAGE_SIDE = 1568
_PROVIDER_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})


def _base_mime(mime: str) -> str:
    return mime.split(";", 1)[0].strip().lower()


def attachment_form(mime_type: str, *, supports_vision: bool | None) -> AttachmentForm:
    """How an attachment reaches the model. Unknown vision support counts as none:
    an image sent to a text-only model fails the call and every later turn."""

    base = _base_mime(mime_type)
    if base.startswith("image/") and base != "image/svg+xml":
        return "image" if supports_vision is True else "image_no_vision"
    if base.startswith("text/") or base == "application/json":
        return "text"
    if base in DOCUMENT_MIMES.values():
        return "document"
    if base == "application/pdf":
        return "pdf"
    return "unsupported"


def attachment_ref(
    *, attachment_id: str, filename: str, mime_type: str, form: AttachmentForm
) -> dict[str, str]:
    return {"id": attachment_id, "filename": filename, "mime_type": mime_type, "form": form}


def _strip_refs(message: Any) -> Any:
    if isinstance(message, BaseMessage):
        if ATTACHMENT_REFS_KEY not in message.additional_kwargs:
            return message
        kwargs = dict(message.additional_kwargs)
        del kwargs[ATTACHMENT_REFS_KEY]
        return message.model_copy(update={"additional_kwargs": kwargs})
    if isinstance(message, Mapping):
        cleaned = {key: value for key, value in message.items() if key != ATTACHMENT_REFS_KEY}
        nested = cleaned.get("additional_kwargs")
        if isinstance(nested, Mapping) and ATTACHMENT_REFS_KEY in nested:
            cleaned["additional_kwargs"] = {
                key: value for key, value in nested.items() if key != ATTACHMENT_REFS_KEY
            }
        return cleaned
    return message


def _is_human(message: Any) -> bool:
    if isinstance(message, BaseMessage):
        return message.type == "human"
    if isinstance(message, Mapping):
        return (message.get("role") or message.get("type")) in {"human", "user"}
    return False


def _with_refs(message: Any, refs: list[dict[str, str]]) -> Any:
    if isinstance(message, BaseMessage):
        kwargs = {**message.additional_kwargs, ATTACHMENT_REFS_KEY: refs}
        return message.model_copy(update={"additional_kwargs": kwargs})
    nested = dict(message.get("additional_kwargs") or {})
    nested[ATTACHMENT_REFS_KEY] = refs
    return {**message, "additional_kwargs": nested}


def _input_parts(payload: Any) -> tuple[list[Any], list[Any]] | None:
    messages = payload.get("messages") if isinstance(payload, Mapping) else payload
    if isinstance(messages, list):
        return [], messages
    if isinstance(messages, Overwrite) and isinstance(messages.value, list):
        count = payload.get(FORK_APPEND_COUNT, 0)
        if type(count) is int and 0 <= count <= len(messages.value):
            split = len(messages.value) - count
            return messages.value[:split], messages.value[split:]
    return None


def _last_new_human(payload: Any) -> Any:
    parts = _input_parts(payload)
    if parts:
        return next((m for m in reversed(parts[1]) if _is_human(m)), None)
    return None


def last_attachment_message_id(payload: Any) -> str | None:
    message = _last_new_human(payload)
    if message is None:
        return None
    value = message.id if isinstance(message, BaseMessage) else message.get("id")
    return value if isinstance(value, str) and value else None


def tag_input_with_attachments(
    payload: Any,
    refs: list[dict[str, str]],
    *,
    default_message_id: str | None = None,
) -> Any:
    """Only submitted messages get new refs. Preserve the trusted checkpoint part of an edit."""
    parts = _input_parts(payload)
    if parts is None:
        return payload
    history, submitted = parts
    tagged = [_strip_refs(message) for message in submitted]
    if refs:
        for index in range(len(tagged) - 1, -1, -1):
            if _is_human(tagged[index]):
                message = _with_refs(tagged[index], refs)
                if default_message_id and not last_attachment_message_id(payload):
                    message = (
                        message.model_copy(update={"id": default_message_id})
                        if isinstance(message, BaseMessage)
                        else {**message, "id": default_message_id}
                    )
                tagged[index] = message
                break
    if isinstance(payload, Mapping):
        messages = (
            Overwrite(value=[*history, *tagged])
            if isinstance(payload.get("messages"), Overwrite)
            else tagged
        )
        return {**payload, "messages": messages}
    return tagged


_DESCRIPTION_LEFT = "이미지 설명은 생략했습니다"


def _note(ref: Mapping[str, Any], reason: str) -> dict[str, str]:
    return {"type": "text", "text": f"[첨부 파일: {ref.get('filename') or '이름 없음'} — {reason}]"}


def _read_text(path: Path) -> tuple[str, bool]:
    with path.open("rb") as fh:
        raw = fh.read(MAX_TEXT_CHARS * 4 + 4)
    text = raw.decode("utf-8", errors="replace")
    truncated = len(text) > MAX_TEXT_CHARS or path.stat().st_size > len(raw)
    return text[:MAX_TEXT_CHARS], truncated


class _PdfEncryptedError(Exception):
    pass


@dataclass(slots=True)
class _PdfCoverage:
    missing: list[int] = field(default_factory=list)
    cutoff: int | None = None
    last: int = 0

    def notice(self) -> str:
        parts = []
        if self.missing:
            pages = ", ".join(str(n) for n in self.missing[:8])
            more = f" 등 총 {len(self.missing)}개 쪽" if len(self.missing) > 8 else ""
            parts.append(f"PDF의 {pages}쪽{more}에서 텍스트를 읽지 못했어요.")
        if self.cutoff:
            span = f"{self.cutoff}쪽"
            if self.last > self.cutoff:
                span += f"부터 {self.last}쪽까지"
            parts.append(f"입력 한도 때문에 PDF의 {span} 일부 내용을 전달하지 못했어요.")
        return " ".join(parts)


def _read_pdf(
    path: Path,
    scans: dict[int, str] | None = None,
    *,
    coverage: _PdfCoverage | None = None,
) -> tuple[str, bool]:
    from pypdf import PdfReader

    if coverage is None:
        coverage = _PdfCoverage()
    if isinstance(scans, PdfPages):
        coverage.last = max(scans.native.keys() | scans.keys(), default=0)
        source = ((n, scans.native.get(n, "")) for n in range(1, coverage.last + 1))
    else:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise _PdfEncryptedError
        coverage.last = len(reader.pages)
        source = ((n, p.extract_text() or "") for n, p in enumerate(reader.pages, 1))
    pages: list[str] = []
    total = 0
    for number, content in source:
        text = content.strip()
        scan = scans.get(number, "").strip() if scans else ""
        if not text and scan and scan not in OCR_FAILURES:
            text = f"[OCR · verify figures against original] {scan}"
        if not text:
            coverage.missing.append(number)
            continue
        page = f"[{number}쪽] {text}"
        total += len(page) + (1 if pages else 0)
        pages.append(page)
        if total > MAX_TEXT_CHARS:
            coverage.cutoff = number
            break
    text = "\n".join(pages)
    return text[:MAX_TEXT_CHARS], len(text) > MAX_TEXT_CHARS


def _text_block(filename: str, text: str, truncated: bool) -> dict[str, str]:
    suffix = f"\n(앞부분 {MAX_TEXT_CHARS}자만 포함)" if truncated else ""
    return {"type": "text", "text": f"[첨부 파일: {filename}]\n```\n{text}\n```{suffix}"}


def _read_image(path: Path, mime_type: str) -> tuple[bytes, str] | None:
    data = path.read_bytes()
    base = _base_mime(mime_type)
    if base in _PROVIDER_IMAGE_MIMES and len(data) <= MAX_IMAGE_BYTES:
        return data, base
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:
            image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            keeps_alpha = image.mode in {"RGBA", "LA", "P"}
            converted = image.convert("RGBA" if keeps_alpha else "RGB")
            out = io.BytesIO()
            if keeps_alpha:
                converted.save(out, format="PNG", optimize=True)
            else:
                converted.save(out, format="JPEG", quality=85)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    encoded = out.getvalue()
    if len(encoded) > MAX_IMAGE_BYTES:
        return None
    return encoded, "image/png" if keeps_alpha else "image/jpeg"


def last_attachment_question(payload: Any) -> str:
    message = _last_new_human(payload)
    if message is None:
        return ""
    content = message.content if isinstance(message, BaseMessage) else message.get("content")
    return attachment_question(content)


def _content_blocks(content: Any) -> list[Any]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if isinstance(content, list):
        return list(content)
    return [{"type": "text", "text": str(content)}]


_expanded_images: ContextVar[set[tuple[str, str]] | None] = ContextVar(
    "expanded_images", default=None
)


def is_expanded_image(block: dict[str, Any]) -> bool:
    return (
        block.keys() == {"type", "base64", "mime_type"}
        and block["type"] == "image"
        and isinstance(block["base64"], str)
        and isinstance(block["mime_type"], str)
        and (block["mime_type"], block["base64"]) in (_expanded_images.get() or set())
    )


def _pages_needed(
    messages: Sequence[AnyMessage], looked_up: Mapping[str, Mapping[str, Any]]
) -> dict[str, list[int | None]]:
    """The recognitions of each PDF that its questions were answered with, ``None`` for the
    whole file. The newest question comes last."""
    needed: dict[str, list[int | None]] = {
        key: [] for key, ref in looked_up.items() if ref.get("form") == "pdf"
    }
    latest = max((i for i, m in enumerate(messages) if m.type == "human"), default=-1)
    for index, message in enumerate(messages):
        if message.type != "human":
            continue
        page = requested_page([message])
        chosen = {str(ref["id"]) for ref in _refs_of(message) if ref.get("approved_block")}
        for ref in _refs_of(message):
            if ref.get("form") == "pdf":
                needed.setdefault(str(ref["id"]), [])
        for key, pages in needed.items():
            if page or key in chosen or index == latest:
                pages.append(page)
    return needed


class AttachmentState(AgentState[Any]):
    moldy_left_out_files: NotRequired[Annotated[dict[str, str | list[int]], PrivateStateAttr]]


class AttachmentInputMiddleware(AgentMiddleware[Any, Any, Any]):
    """Expand attachment references into model content blocks for each call."""

    state_schema = AttachmentState

    def __init__(
        self,
        inputs: AttachmentInputs,
        *,
        context_window: int | None = None,
        text_only_tools: bool = False,
    ):
        super().__init__()
        self._documents = DocumentTools(inputs, text_only=text_only_tools)
        self._window = context_window
        self._receipt = inputs.receipt
        self.tools = (
            self._documents.tools()
            if settings.document_range_tools and inputs.load and inputs.receipt
            else []
        )
        self.tools += self._documents.working_tools()
        self._recognize = inputs.recognize
        self._parse = inputs.parse
        self._hold = inputs.hold
        self._skipped = inputs.skipped
        self._incomplete: set[str] = set()
        self._pdf_gaps: dict[str, _PdfCoverage] = {}
        self._files = dict(inputs.files)
        self._supports_vision = inputs.supports_vision
        self._blocks: dict[str, dict[str, Any]] = {}
        self._describe_image = inputs.describe_image
        self._load_files = inputs.load

    async def _load_new_files(self, request: ModelRequest) -> None:
        if self._load_files is None:
            return
        wanted = {str(ref["id"]) for message in request.messages for ref in _refs_of(message)}
        wanted |= self._documents.looked_up(request).keys()
        if not wanted:
            return
        found: Mapping[str, AttachmentFile] = {}
        try:
            found = await self._load_files(wanted)
        finally:
            invalid = {
                key
                for key in wanted
                if key not in found or (key in self._files and found[key] != self._files[key])
            }
            for key in invalid:
                self._files.pop(key, None)
                self._blocks.pop(key, None)
                self._incomplete.discard(key)
                self._pdf_gaps.pop(key, None)
            if invalid:
                self._documents.forget(invalid)
        self._files.update({key: value for key, value in found.items() if key in wanted})

    def _block(
        self, ref: Mapping[str, Any], message: AnyMessage, *, image_allowed: bool, current: bool
    ) -> dict[str, Any]:
        attachment = self._files.get(str(ref["id"]))
        form = ref.get("form")
        if attachment is None:
            if ref.get("document_kind"):
                return {"type": "text", "text": "[사용할 수 없는 자료]"}
            return _note(ref, "파일을 찾을 수 없어 전달하지 못했습니다")
        withheld = "지난번에 읽지 못한 파일입니다. 다시 시도하려면 파일을 선택하세요"
        if attachment.id in self._skipped:
            return _note(ref, withheld)
        if form == "image_description":
            return _note(ref, _DESCRIPTION_LEFT)
        if form == "image_no_vision" or (form == "image" and self._supports_vision is not True):
            return _note(ref, "현재 모델이 이미지를 지원하지 않아 내용을 전달하지 못했습니다")
        if form == "image" and not image_allowed:
            return _note(ref, f"이미지가 중복되거나 {MAX_IMAGES_PER_CALL}개를 넘어 생략했습니다")
        if form not in {"image", "text", "pdf", "document"}:
            return _note(ref, f"{attachment.mime_type} 형식은 아직 모델에 전달하지 않습니다")
        if not attachment.path.is_file():
            self._blocks.pop(attachment.id, None)
            return _note(ref, "파일을 찾을 수 없어 전달하지 못했습니다")
        if digest := ref.get("content_sha256") or attachment.digest:
            with attachment.path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("Document content changed")
        block = self._blocks.get(attachment.id)
        if block is None and form == "document":
            block = _note(ref, "문서를 분석하지 못했습니다")
        elif block is None:
            block = self._load(attachment, form)
            self._blocks[attachment.id] = block
        if block["type"] == "image" and (images := _expanded_images.get()) is not None:
            images.add((block["mime_type"], block["base64"]))
        unread = attachment.id in self._documents.restricted or attachment.id in self._pdf_gaps
        if unread and not current and not self._answered_with(ref, message, block):
            return _note(ref, withheld)
        return block

    def _answered_with(
        self, ref: Mapping[str, Any], message: AnyMessage, block: Mapping[str, Any]
    ) -> bool:
        """An earlier question got this much of a file that could not be read whole: the page it
        named, or the part that the person chose."""
        if choice := ref.get("approved_block"):
            return choice == hashlib.sha256(block.get("text", "").encode()).hexdigest()
        page = requested_page([message]) if ref.get("form") == "pdf" else None
        return page is not None and self._documents.legible(str(ref["id"]), page)

    def _load(self, attachment: AttachmentFile, form: str) -> dict[str, Any]:
        ref = {"filename": attachment.filename}
        if form == "pdf":
            return self._load_pdf(attachment)
        try:
            if form == "text":
                return _text_block(attachment.filename, *_read_text(attachment.path))
            image = _read_image(attachment.path, attachment.mime_type)
        except OSError:
            logger.warning("attachment read failed id=%s", attachment.id, exc_info=True)
            return _note(ref, "파일을 읽지 못해 전달하지 못했습니다")
        if image is None:
            return _note(ref, "이미지를 변환하지 못해 전달하지 못했습니다")
        data, mime_type = image
        encoded = base64.b64encode(data).decode("ascii")
        return {
            "type": "image",
            "base64": encoded,
            "mime_type": mime_type,
        }

    def _load_pdf(self, attachment: AttachmentFile) -> dict[str, Any]:
        ref = {"filename": attachment.filename}
        gaps = _PdfCoverage()
        self._pdf_gaps.pop(attachment.id, None)
        try:
            text, truncated = _read_pdf(
                attachment.path, self._documents.scans.get(attachment.id), coverage=gaps
            )
        except _PdfEncryptedError:
            return _note(ref, "암호가 걸린 PDF라 내용을 전달하지 못했습니다")
        except Exception:
            logger.warning("attachment pdf read failed id=%s", attachment.id, exc_info=True)
            return _note(ref, "PDF를 읽지 못해 전달하지 못했습니다")
        if truncated or gaps.missing:
            self._pdf_gaps[attachment.id] = gaps
        if not text:
            return _note(ref, "PDF에 추출할 텍스트가 없습니다(스캔 문서일 수 있음)")
        return _text_block(attachment.filename, text, truncated)

    def _expand(
        self,
        request: ModelRequest,
        descriptions: Mapping[tuple[int, int], str] | None = None,
        latest: int | None = None,
    ) -> list[AnyMessage] | None:
        """Blocks for the references of each message. ``latest`` is the newest question. The
        delivery sends an image once, so with it every place of a shown image gets one."""
        messages = request.messages
        tagged = [(index, _refs_of(message)) for index, message in enumerate(messages)]
        tagged = [(index, refs) for index, refs in tagged if refs]
        if not tagged:
            return None
        shown = self._documents.shown_images(request, self._files)

        def allowed(ref: Mapping[str, Any], place: tuple[int, int]) -> bool:
            image = self._files.get(str(ref["id"]))
            first = shown.get((image.digest if image else None) or str(ref["id"]))
            return first is not None and (first == place or (bool(self._receipt) and first < place))

        expanded = list(messages)
        for index, refs in tagged:
            message = messages[index]
            blocks = _content_blocks(message.content)
            blocks += [
                _note(ref, descriptions[index, position])
                if descriptions and (index, position) in descriptions
                else self._block(
                    ref,
                    message,
                    image_allowed=allowed(ref, (index, position)),
                    current=latest is None or index == latest,
                )
                for position, ref in enumerate(refs)
            ]
            metadata = (
                {STEER_ATTACHMENT_PROJECTION: (refs, content_digest(blocks))}
                if message.response_metadata.get(STEER_INPUT_MARKER)
                else {}
            )
            expanded[index] = HumanMessage(
                content=blocks, id=message.id, name=message.name, response_metadata=metadata
            )
        return expanded

    def _project_history(self, request: ModelRequest) -> ModelRequest:
        """Only suppress obsolete artifact bytes in the model view of older questions.

        Preserve the submitted references on the checkpoint. The current question can
        intentionally pin an older version, including after a tool approval or replay.
        """
        if not any(file.superseded for file in self._files.values()):
            return request
        messages = list(request.messages)
        for index in range(newest_question(messages)):
            message = messages[index]
            refs = _refs_of(message)
            kept = [
                dict(ref)
                for ref in refs
                if not (
                    ref.get("document_kind") == "artifact"
                    and (file := self._files.get(str(ref["id"])))
                    and file.superseded
                )
            ]
            if len(kept) != len(refs):
                messages[index] = _with_refs(message, kept) if kept else _strip_refs(message)
        return request.override(messages=messages)

    def wrap_model_call(self, request: ModelRequest, handler: Any) -> Any:
        request = self._project_history(request)
        expanded = self._expand(request)
        return handler(request if expanded is None else request.override(messages=expanded))

    async def awrap_model_call(self, request: ModelRequest, handler: Any) -> Any:
        token = _expanded_images.set(set())
        try:
            return await self._with_attachments(request, handler)
        finally:
            _expanded_images.reset(token)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        """A call that waited for an approval may run before this process called the model."""
        if not self._documents.aliases:
            self._documents.number((request.state or {}).get("messages") or ())
        return await handler(request)

    def _with_working_tools(self, request: ModelRequest) -> ModelRequest:
        """Without the tools for a working document while this branch has not named one."""
        names = self._documents.inputs.working_tools
        if not names or any(
            ref.get("working_generation")
            for message in branch_messages(request)
            for ref in _refs_of(message)
        ):
            return request
        kept = [tool for tool in request.tools if getattr(tool, "name", None) not in names]
        return request.override(tools=kept)

    async def _with_attachments(self, request: ModelRequest, handler: Any) -> Any:
        request = self._with_working_tools(request)
        saved = (getattr(request, "state", None) or {}).get(LEFT_OUT_FILES_CHANNEL) or {}
        self._documents.recall(saved, model_input_window(self._window, request))
        self._documents.number(branch_messages(request))
        await self._load_new_files(request)
        request = self._project_history(request)
        lookups = self._documents.looked_up(request)
        looked_up = {
            key: ref
            for key, ref in lookups.items()
            if (file := self._files.get(key)) and not file.superseded
        }
        image_text = self._documents.inputs.image_text
        if image_text and self._receipt:
            shown = self._documents.shown_images(request, self._files)
            for index, message in enumerate(request.messages):
                for position, ref in enumerate(_refs_of(message)):
                    key = str(ref["id"])
                    image = self._files.get(key)
                    if (
                        not image
                        or not image.digest
                        or key in self._skipped
                        or key in self._documents.image_text
                        or shown.get(image.digest) != (index, position)
                    ):
                        continue
                    try:
                        text = await image_text(image)
                    except (OSError, TimeoutError, ValueError):
                        text = ""
                    self._documents.image_text[key] = text
            if shown:
                await self._load_new_files(request)
        if self._recognize:
            needed = _pages_needed(request.messages, looked_up)
            for key in needed.keys() - self._skipped:
                pdf = self._files.get(key)
                if pdf is None or not pdf.digest:
                    continue
                for page in needed[key]:
                    scans = self._documents.scan(key, page)
                    if scans is None:
                        self._blocks.pop(key, None)
                        self._pdf_gaps.pop(key, None)
                    elif not page or scans.get(page) != "OCR limit reached":
                        continue
                    try:
                        read = await self._recognize(key, pdf.path, pdf.digest, page)
                    except (OSError, ValueError):
                        break
                    self._documents.scanned(key, read, None if scans is None else page)
            if needed:
                await self._load_new_files(request)
        if self._parse:
            pending = {
                str(r["id"])
                for r in (*looked_up.values(), *(r for m in request.messages for r in _refs_of(m)))
                if r.get("form") == "document"
            }
            for key in pending - self._blocks.keys() - self._skipped:
                if file := self._files.get(key):
                    try:
                        text = await self._documents.parsed(file)
                        if getattr(text, "partial", False) or not text.strip():
                            self._incomplete.add(key)
                        self._blocks[key] = _text_block(
                            file.filename, text[:MAX_TEXT_CHARS], len(text) > MAX_TEXT_CHARS
                        )
                    except (ValueError, OSError, TimeoutError):
                        self._incomplete.add(key)
                        self._blocks[key] = _note(
                            {"filename": file.filename}, "문서를 분석하지 못했습니다"
                        )
            if pending:
                await self._load_new_files(request)
        descriptions, described_places = {}, {}
        if self._describe_image is not None:
            described = [
                (index, position, ref)
                for index, message in enumerate(request.messages)
                for position, ref in enumerate(_refs_of(message))
                if ref.get("form") == "image_description" and ref["id"] in self._files
            ]
            limit = MAX_DESCRIPTION_INPUT_CHARS
            for index, position, ref in described[images_to_leave(len(described)) :]:
                message = request.messages[index]
                if self._documents.has_left(message, index, str(ref["id"])):
                    continue
                note = await self._describe_image(ref, attachment_question(message.content))
                descriptions[index, position] = (
                    note if len(note) <= limit else note[: limit - 1] + "…"
                )
                described_places[index, position] = _note(ref, _DESCRIPTION_LEFT)
        latest = max((i for i, m in enumerate(request.messages) if m.type == "human"), default=-1)
        refs = _refs_of(request.messages[latest]) if latest >= 0 else []
        active = {
            str(r["id"]): r for r in refs if r["form"] in ("pdf", "text", "document", "image")
        }
        issues = self._incomplete | {
            key
            for key, scans in self._documents.scans.items()
            if any(value in OCR_FAILURES or not value.strip() for value in scans.values())
        }
        self._documents.restricted = issues | set(self._skipped)
        expanded = await asyncio.to_thread(self._expand, request, descriptions, latest)
        if expanded is None and lookups:
            expanded = list(request.messages)
        issues.update(self._pdf_gaps)
        self._documents.restricted.update(self._pdf_gaps)
        if not expanded or not self._receipt:
            result = await handler(
                request if expanded is None else request.override(messages=expanded)
            )
            await self._record(result, [])
            return result
        evidence = await self._documents.fit(
            request, expanded, self._files, self._window, described_places
        )
        target_page = requested_page(request.messages)
        complete_pages = {
            (file.digest or file.id, file.mime_type, item["page"])
            for item in evidence
            if item.get("page")
            and (file := self._files.get(item["ref"]["id"]))
            and not item.get("partial")
            and not item.get("omitted_reason")
            and item["ref"].get("form") == "pdf"
        }
        supplied_images = {
            file.digest or file.id
            for item in evidence
            if item["ref"].get("form") == "image"
            and not item.get("omitted_reason")
            and (file := self._files.get(item["ref"]["id"]))
        }
        unavailable = set()
        choices = {}
        for key, ref in active.items():
            if ref["form"] == "image":
                image = self._files.get(key)
                if not image or (image.digest or image.id) not in supplied_images:
                    unavailable.add(key)
                continue
            block = self._blocks.get(key, {}).get("text", "")
            if (
                key not in self._files
                or "\n```\n" not in block
                or not block.split("\n```\n", 1)[1].rsplit("\n```", 1)[0].strip()
            ):
                unavailable.add(key)
                continue
            digest = hashlib.sha256(block.encode()).hexdigest()
            choices[key] = digest
            file = self._files[key]
            complete = (file.digest or file.id, file.mime_type, target_page) in complete_pages
            if key in issues and not complete and ref.get("approved_block") != digest:
                unavailable.add(key)
            if ref.get("approved_block") and ref["approved_block"] != digest:
                unavailable.add(key)
        over_limit = set()
        for item in evidence:
            key = item["ref"]["id"]
            if (
                key in active
                and active[key]["form"] == "pdf"
                and key not in issues
                and (file := self._files.get(key))
                and (file.digest or key) in self._documents.cut
                and (file.digest or key, file.mime_type, target_page) not in complete_pages
            ):
                over_limit.add(key)
                unavailable.add(key)
                choices.pop(key, None)
            if key in issues and not item.get("page") and not item.get("omitted_reason"):
                item["partial"] = True
            if (
                key in active
                and active[key]["form"] != "image"
                and item.get("omitted_reason") in {"budget", "unavailable"}
                and not any(
                    ev["ref"]["id"] == key and not ev.get("omitted_reason") for ev in evidence
                )
            ):
                unavailable.add(key)
                choices.pop(key, None)
        if unavailable:
            if self._hold:
                missing = {
                    key: sorted(
                        page
                        for page, value in scans.items()
                        if value in OCR_FAILURES or not value.strip()
                    )
                    for key, scans in self._documents.scans.items()
                    if key in active
                }
                for key in self._pdf_gaps.keys() & active.keys():
                    missing[key] = sorted(
                        set(missing.get(key, [])) | set(self._pdf_gaps[key].missing)
                    )
                for item in evidence:
                    if (
                        item.get("omitted_reason")
                        and item.get("page")
                        and item["ref"]["id"] in active
                    ):
                        key = item["ref"]["id"]
                        missing[key] = sorted({*missing.get(key, []), item["page"]})
                await self._hold(list(active), choices, missing)
            message = "필요한 문서를 모두 읽지 못해 답변을 보류했어요. "
            pdfs = [
                key for key, ref in active.items() if ref["form"] == "pdf" and key in unavailable
            ]
            no_room = any(
                item.get("omitted_reason") == "budget" and item["ref"]["id"] in pdfs
                for item in evidence
            )
            if no_room and model_input_window(self._window, request) is not None:
                message += (
                    "모델의 입력 한도가 부족해 PDF 내용을 전달하지 못했어요. "
                    "새 대화에서 필요한 쪽만 요청하거나 입력 한도가 더 큰 모델을 선택해 주세요. "
                )
            elif pdfs:
                if over_limit:
                    message += "모델의 입력 한도 때문에 PDF 내용이 일부만 들어가요. "
                elif len(pdfs) == 1 and pdfs[0] in self._pdf_gaps:
                    message += self._pdf_gaps[pdfs[0]].notice() + " "
                else:
                    message += "첨부한 PDF에서 필요한 내용을 모두 확인할 수 없어요. "
                message += "필요한 쪽을 지정하거나 텍스트 파일을 첨부해 주세요. "
            if model_input_window(self._window, request) is None and any(
                item.get("omitted_reason") == "budget" and item["ref"]["id"] in unavailable
                for item in evidence
            ):
                message += "모델의 입력 한도를 설정한 뒤 다시 시도해 주세요."
            elif choices and settings.document_read_v2:
                message += "읽힌 범위만 사용하려면 아래에서 자료를 선택하고 다시 질문해 주세요."
            elif not pdfs:
                message += "파일 상태와 입력 한도를 확인하고 다시 시도해 주세요."
            message = message.rstrip()
            note_document_hold(message)
            return ModelResponse(result=[AIMessage(content=message)])
        for message in expanded:
            projection = message.response_metadata.get(STEER_ATTACHMENT_PROJECTION)
            if projection:
                message.response_metadata[STEER_ATTACHMENT_PROJECTION] = (
                    projection[0],
                    content_digest(message.content),
                )
        result = await handler(request.override(messages=expanded))
        await self._record(result, evidence)
        if self._documents.left == saved:
            return result
        return ExtendedModelResponse(
            result, Command(update={LEFT_OUT_FILES_CHANNEL: self._documents.left})
        )

    async def _record(self, answer: Any, evidence: list[dict[str, Any]]) -> None:
        if not self._receipt or not self._documents.aliases:
            return
        marks = verify_citations(answer, evidence)
        if sources := answer_sources(evidence, marks):
            await self._receipt(sources)


def attachment_manifest(refs: Iterable[Mapping[str, str]], *, supports_vision: bool | None) -> dict:
    """The run record of what this input's attachments became for the model."""

    return {
        "supports_vision": supports_vision,
        "items": [dict(ref) for ref in refs],
    }
