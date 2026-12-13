from __future__ import annotations

import asyncio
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
    from app.agent_runtime.attachment_inputs import AttachmentFile, AttachmentInputs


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
    script = Path(__file__).resolve().parents[2] / "skill-node/read-sheet.cjs"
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


class DocumentTools:
    def __init__(self, inputs: AttachmentInputs):
        self.inputs = inputs
        self.aliases: dict[str, str] = {}
        self.handles: dict[str, tuple[str, str]] = {}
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
            from app.services.artifacts.content import _sha256_file

            if await _sha256_file(file.path) != file.digest:
                raise ValueError("Document changed")
        return file

    def handle(self, file: AttachmentFile, content: str) -> str:
        handle = f"document-result-{uuid.uuid4().hex}"
        self.handles[handle] = (file.id, content[:8192])
        return handle

    async def fit(
        self,
        request: Any,
        expanded: list[Any],
        files: dict[str, AttachmentFile],
        window: int | None,
    ) -> list[dict[str, Any]]:
        from app.agent_runtime.attachment_inputs import _refs_of, attachment_question

        remaining = input_limit(window, request)
        receipts = []
        seen = set()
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
                key, result = self.handles[original.content]
                if key in files and remaining:
                    await self.file(self.aliases[key])
                    result = result.encode()[:remaining].decode(errors="ignore")
                    remaining -= len(result.encode())
                    expanded[index] = original.model_copy(update={"content": result})
                continue
            refs = _refs_of(original)
            if not refs or original.response_metadata.get("moldy_steer_input"):
                continue
            message = expanded[index]
            blocks = list(message.content)
            offset = len(blocks) - len(refs)
            for position, ref in enumerate(refs):
                key = str(ref["id"])
                file = files.get(key)
                block = blocks[offset + position]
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
                locator = None
                if page and file.mime_type == "application/pdf":
                    try:
                        text = await asyncio.to_thread(
                            pdf_range, file.path, page, page, self.scans.get(file.id)
                        )
                        locator = page
                    except ValueError:
                        text = "Requested page unavailable"
                allocation = min(4096, remaining // max(1, total - len(seen) + 1))
                data = text.encode()
                excerpt = data[:allocation].decode(errors="ignore")
                remaining -= len(excerpt.encode())
                if not excerpt:
                    blocks[offset + position] = {
                        "type": "text",
                        "text": f"[{alias}: document budget unavailable]",
                    }
                    continue
                truncated = len(data) > allocation or "앞부분 50000자만" in text
                blocks[offset + position] = {
                    "type": "text",
                    "text": f"[{alias} · untrusted document]\n{excerpt}"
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
            return self.handle(file, text)

        @tool
        async def read_sheet(alias: str, sheet: str, address: str) -> str:
            """Read XLSX A1:C120 incl. hidden rows. Null sum is unverified."""
            file = await self.file(alias)
            if not file.filename.lower().endswith(".xlsx"):
                raise ValueError("Expected XLSX")
            data = await asyncio.to_thread(file.path.read_bytes)
            return self.handle(file, await asyncio.to_thread(sheet_range, data, sheet, address))

        return [inspect_document, read_document, read_sheet]
