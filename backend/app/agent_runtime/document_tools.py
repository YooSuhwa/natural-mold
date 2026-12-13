from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from langchain_core.tools import BaseTool, tool

from app.config import settings

if TYPE_CHECKING:
    from app.agent_runtime.attachment_contract import AttachmentFile, AttachmentInputs


def pdf_range(path: Path, first: int, last: int, scans: dict[int, str] | None = None) -> str:
    from pypdf import PdfReader

    reader = PdfReader(path)
    if first < 1 or last < first or last - first >= 10 or last > len(reader.pages):
        raise ValueError("Invalid page range")
    results = []
    for n in range(first, last + 1):
        text = (reader.pages[n - 1].extract_text() or "").strip()
        if not text and scans and n in scans:
            text = f"[OCR · verify figures against original] {scans[n]}"
        results.append(f"[{n}쪽] {text}")
    return "\n".join(results)


def sheet_range(data: bytes, sheet: str, address: str) -> str:
    if (
        not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}:[A-Z]{1,3}[1-9]\d{0,6}", address)
        or not 1 <= len(sheet) <= 31
    ):
        raise ValueError("Invalid sheet selection")
    script = Path(settings.skill_node_modules_dir).absolute().parent / "read-sheet.cjs"
    result = subprocess.run(  # noqa: S603
        [settings.skill_node_binary, "--max-old-space-size=256", str(script), sheet, address],
        env={"PATH": os.environ["PATH"]},
        input=data,
        capture_output=True,
        timeout=15,
        check=True,
    )
    return result.stdout.decode()


def input_limit(window: int | None, request: Any) -> int:
    if not window:
        return 0
    from langchain_core.messages.utils import count_tokens_approximately

    history = list(request.messages)
    if getattr(request, "system_message", None):
        history.insert(0, request.system_message)
    used = count_tokens_approximately(history)
    tools = sum(
        len(str(getattr(tool, "description", tool))) for tool in getattr(request, "tools", [])
    )
    return max(0, min(8192, int(window * 0.9) - used - tools - 4096))


def citation(alias: str, page: int | None = None, selection: str | None = None) -> str:
    location = selection or (f"p{page}" if page else "")
    return f"[{alias}:{location}]" if location else f"[{alias}]"


def verify_citations(response: Any, evidence: list[dict]) -> None:
    """Only match literal markers against the exact blocks in this model call."""
    response = getattr(response, "model_response", response)
    messages = getattr(response, "result", [response])
    if not messages or not evidence:
        return
    answer = messages[-1]
    if getattr(answer, "type", None) != "ai" or getattr(answer, "tool_calls", None):
        return
    markers = set(re.findall(r"\[doc[0-9]+(?::[^\[\]\n]{1,100})?\]", answer.text))
    known = set()
    for item in evidence:
        if item.get("omitted_reason") or not item.get("alias"):
            continue
        marker = citation(item["alias"], item.get("page"), item.get("selection"))
        known.add(marker)
        item["cited"] = marker in markers
    if markers - known:
        evidence[0]["unverified_citation"] = True


class DocumentTools:
    def __init__(self, inputs: AttachmentInputs):
        self.inputs = inputs
        self.aliases: dict[str, str] = {}
        self.handles: dict[str, tuple[str, str, int | None, str | None, bool]] = {}
        self.scans: dict[str, dict[int, str]] = {}
        self.documents: dict[str, str] = {}

    def alias(self, key: str) -> str:
        return self.aliases.setdefault(key, f"doc{len(self.aliases) + 1}")

    async def file(self, alias: str) -> AttachmentFile:
        key = next((key for key, value in self.aliases.items() if value == alias), None)
        if not key or not self.inputs.load:
            raise ValueError("Unknown document")
        file = (await self.inputs.load([key])).get(key)
        if not file:
            raise ValueError("Document unavailable")
        if file.digest:

            def verify() -> str:
                with file.path.open("rb") as stream:
                    return hashlib.file_digest(stream, "sha256").hexdigest()

            if await asyncio.to_thread(verify) != file.digest:
                raise ValueError("Document changed")
        return file

    def handle(
        self,
        file: AttachmentFile,
        content: str,
        page: int | None = None,
        selection: str | None = None,
        image: bool = False,
    ) -> str:
        handle = f"document-result-{uuid.uuid4().hex}"
        if image:
            existing = [h for h, data in self.handles.items() if data[-1]]
            if len(existing) >= 2:
                self.handles.pop(existing[0])
        if len(self.handles) >= 64:
            self.handles.pop(next(iter(self.handles)))
        self.handles[handle] = (
            file.id,
            content if image else content[:8193],
            page,
            selection,
            image,
        )
        return handle

    async def fit(
        self,
        request: Any,
        expanded: list[Any],
        files: dict[str, AttachmentFile],
        window: int | None,
    ) -> list[dict[str, Any]]:
        from app.agent_runtime.attachment_contract import (
            MAX_IMAGES_PER_CALL,
            _refs_of,
            attachment_question,
        )

        sources = {
            str(ref["id"]): dict(ref) for message in request.messages for ref in _refs_of(message)
        }
        images = sum(ref.get("form") == "image" for ref in sources.values())
        remaining = input_limit(window, request)
        receipts: list[dict[str, Any]] = []

        def omit(
            key: str, reason: str, location: int | None = None, selection: str | None = None
        ) -> None:
            if key in sources:
                receipts.append(
                    {
                        "ref": sources[key],
                        "page": location,
                        "selection": selection,
                        "omitted_reason": reason,
                    }
                )

        seen = set()
        supplied: dict[tuple[str, str, int | None, str | None, bool], str] = {}

        def segment(
            file: AttachmentFile,
            page: int | None,
            selection: str | None = None,
            image: bool = False,
        ) -> tuple[str, str, int | None, str | None, bool]:
            return (file.digest or file.id, file.mime_type, page, selection, image)

        latest = next(
            (
                attachment_question(m.content)
                for m in reversed(request.messages)
                if m.type == "human"
            ),
            "",
        )
        page_match = re.search(
            r"(?:page\s+([1-9]\d{0,4})|([1-9]\d{0,4})\s*(?:쪽|페이지))", latest, re.I
        )
        page = int(page_match.group(1) or page_match.group(2)) if page_match else None
        total = sum(len(_refs_of(m)) for m in request.messages)
        for index in reversed(range(len(expanded))):
            original = request.messages[index]
            if (
                original.type == "tool"
                and isinstance(original.content, str)
                and original.content in self.handles
            ):
                key, result, location, selection, image = self.handles[original.content]
                expanded[index] = original.model_copy(
                    update={"content": "[document result unavailable]"}
                )
                if key not in files:
                    continue
                if not remaining:
                    omit(key, "budget", location, selection)
                    continue
                current = await self.file(self.aliases[key])
                token = segment(current, location, selection, image)
                if (location or selection) and token in supplied:
                    expanded[index] = original.model_copy(
                        update={"content": f"[Already supplied by {supplied[token]}]"}
                    )
                    continue
                if image:
                    if (
                        self.inputs.supports_vision is not True
                        or images >= MAX_IMAGES_PER_CALL
                        or remaining < 2048
                    ):
                        omit(
                            key,
                            "vision" if self.inputs.supports_vision is not True else "budget",
                            location,
                            selection,
                        )
                        continue
                    images += 1
                    remaining -= 2048
                    partial = False
                    expanded[index] = original.model_copy(
                        update={
                            "content": [
                                {"type": "image", "base64": result, "mime_type": "image/jpeg"}
                            ]
                        }
                    )
                else:
                    excerpt = result.encode()[:remaining].decode(errors="ignore")
                    if not excerpt:
                        continue
                    partial = len(excerpt) < len(result)
                    remaining -= len(excerpt.encode())
                    marker = citation(self.aliases[key], location, selection)
                    expanded[index] = original.model_copy(
                        update={
                            "content": f"Cite {marker} when used.\n"
                            + excerpt
                            + (" (partial)" if partial else "")
                        }
                    )
                if location or selection:
                    supplied[token] = self.aliases[key]
                if key in sources and (location or selection):
                    receipts.append(
                        {
                            "ref": sources[key],
                            "alias": self.aliases[key],
                            "page": location,
                            "selection": selection,
                            "partial": partial,
                        }
                    )
                continue
            refs = _refs_of(original)
            if not refs:
                continue
            message = expanded[index]
            blocks = list(message.content)
            offset = len(blocks) - len(refs)
            for position, ref in enumerate(refs):
                key = str(ref["id"])
                file = files.get(key)
                block = blocks[offset + position]
                if (
                    file
                    and ref.get("form") in {"image", "image_no_vision"}
                    and isinstance(block, dict)
                    and block.get("type") != "image"
                ):
                    if key in seen:
                        continue
                    omit(
                        key, "vision" if self.inputs.supports_vision is not True else "unavailable"
                    )
                    continue
                if (
                    file
                    and isinstance(block, dict)
                    and block.get("type") == "image"
                    and key not in seen
                ):
                    receipts.append(
                        {"ref": dict(ref), "alias": self.alias(key), "page": None, "partial": False}
                    )
                    seen.add(key)
                if (
                    not file
                    or not isinstance(block, dict)
                    or ref.get("form") not in {"text", "pdf", "document"}
                ):
                    continue
                text = block.get("text", "")
                if "\n```\n" not in text:
                    continue
                alias = self.alias(key)
                if key in seen:
                    blocks[offset + position] = {"type": "text", "text": f"[{alias}]"}
                    continue
                seen.add(key)
                token = segment(file, page if file.mime_type == "application/pdf" else None)
                if token in supplied:
                    blocks[offset + position] = {
                        "type": "text",
                        "text": f"[{alias}: same input as {supplied[token]}]",
                    }
                    continue
                locator = None
                if page and file.mime_type == "application/pdf":
                    try:
                        text = await asyncio.to_thread(
                            pdf_range, file.path, page, page, self.scans.get(file.id)
                        )
                        locator = page
                    except ValueError:
                        omit(key, "unavailable", page)
                        blocks[offset + position] = {
                            "type": "text",
                            "text": f"[{alias}: requested page unavailable]",
                        }
                        continue
                allocation = min(4096, remaining // max(1, total - len(seen) + 1))
                data = text.encode()
                excerpt = data[:allocation].decode(errors="ignore")
                remaining -= len(excerpt.encode())
                if not excerpt:
                    omit(key, "budget", locator)
                    blocks[offset + position] = {
                        "type": "text",
                        "text": f"[{alias}: document budget unavailable]",
                    }
                    continue
                supplied[token] = alias
                marker = citation(alias, locator)
                truncated = len(data) > allocation or "앞부분 50000자만" in text
                blocks[offset + position] = {
                    "type": "text",
                    "text": f"[{alias} · untrusted document] Cite {marker}.\n{excerpt}"
                    + (" (partial)" if truncated else ""),
                }
                receipts.append(
                    {"ref": dict(ref), "alias": alias, "page": locator, "partial": truncated}
                )
            expanded[index] = message.model_copy(update={"content": blocks})
        return receipts

    def tools(self) -> list[BaseTool]:
        @tool
        async def inspect_document(alias: str) -> str:
            """Inspect a document alias from the current chat. Returns its format and name."""
            file = await self.file(alias)
            return self.handle(
                file,
                json.dumps({"name": file.filename, "type": file.mime_type}, ensure_ascii=False),
            )

        @tool
        async def read_document(alias: str, first: int, last: int) -> str:
            """Read up to 10 PDF pages or 200 text lines. 1-based, inclusive."""
            file = await self.file(alias)
            if file.mime_type == "application/pdf":
                text = await asyncio.to_thread(
                    pdf_range, file.path, first, last, self.scans.get(file.id)
                )
            else:
                if first < 1 or last < first or last - first >= 200:
                    raise ValueError("Invalid line range")
                if file.id in self.documents:
                    source = self.documents[file.id]
                elif file.mime_type.startswith("text/") or file.mime_type == "application/json":
                    source = await asyncio.to_thread(
                        file.path.read_text, encoding="utf-8", errors="replace"
                    )
                else:
                    raise ValueError("Unsupported document")
                text = "\n".join(source.splitlines()[first - 1 : last])
            pdf = file.mime_type == "application/pdf"
            return self.handle(
                file,
                text,
                first if pdf else None,
                (f"pp. {first}–{last}" if first != last else None) if pdf else f"L{first}–{last}",
            )

        @tool
        async def read_sheet(alias: str, sheet: str, address: str) -> str:
            """Read XLSX A1:C120 incl. hidden rows. Null sum is unverified."""
            file = await self.file(alias)
            if not file.filename.lower().endswith(".xlsx"):
                raise ValueError("Expected XLSX")
            data = await asyncio.to_thread(file.path.read_bytes)
            return self.handle(
                file,
                await asyncio.to_thread(sheet_range, data, sheet, address),
                selection=f"{sheet}!{address}",
            )

        @tool
        async def render_page(alias: str, page: int) -> str:
            """Render one PDF page for visual inspection. Page numbering starts at 1."""
            if (
                self.inputs.render is None
                or self.inputs.supports_vision is not True
                or not 1 <= page <= 100000
            ):
                raise ValueError("Page rendering unavailable")
            file = await self.file(alias)
            if file.mime_type != "application/pdf" or not file.digest:
                raise ValueError("Expected a pinned PDF")
            data = await asyncio.to_thread(file.path.read_bytes)
            if hashlib.sha256(data).hexdigest() != file.digest:
                raise ValueError("Document changed")
            rendered = await self.inputs.render(data, page)
            return self.handle(file, rendered, page, image=True)

        tools: list[BaseTool] = [inspect_document, read_document, read_sheet]
        if self.inputs.supports_vision is True and self.inputs.render:
            tools.append(render_page)
        return tools
