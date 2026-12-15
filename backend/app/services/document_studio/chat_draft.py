"""Compose immutable text revisions from successful chat messages. No files or code execution."""

import ast
import io
import json
import re
import tokenize
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Literal

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import Field

from app.schemas.document_editing import EditorInput
from app.services.document_studio import SKILLS
from app.services.document_studio.authored import Project

_SCOPE: ContextVar[tuple[str, Sequence[Any]]] = ContextVar("studio_chat", default=("", ()))
_NAME = "compose_studio_draft"


@contextmanager
def chat(room: str, messages: Sequence[Any]) -> Iterator[None]:
    token = _SCOPE.set((room, messages))
    try:
        yield
    finally:
        _SCOPE.reset(token)


_HEX = "0123456789abcdef"
_LETTERS = "ghijklmnopqrstuv"


def encode_id(digest: str) -> str:
    return digest.translate(str.maketrans(_HEX, _LETTERS))


def decode_id(value: str) -> str:
    return value.translate(str.maketrans(_LETTERS, _HEX))


class DiagramJob(EditorInput):
    kind: Literal["diagram"]
    title: str = Field(pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]{0,79}$")
    inputs: list[str] = Field(default_factory=list, max_length=0)


@dataclass(frozen=True, slots=True)
class Draft[T: Project | DiagramJob]:
    job: T
    code: bytes

    def key(self, room: str) -> str:
        return encode_id(self.original_key(room))

    def original_key(self, room: str) -> str:
        header = self.job.model_dump_json().encode()
        return sha256(room.encode() + b"\0" + header + b"\0" + self.code).hexdigest()[:32]


def _file_stem(title: str) -> str:
    if not isinstance(title, str) or len(title) > 80:
        raise ValueError
    cleaned = re.sub(r"[,，·:：!?！？‘’“”–—…]+", " ", title)
    return title if cleaned == title else re.sub(" +", " ", cleaned).strip(" ")


def _apply(
    known: dict[str, Draft[Project | DiagramJob]],
    *,
    code: str,
    kind: str = "",
    title: str = "",
    inputs: list[str] | None = None,
    base: str = "",
    old: str = "",
) -> Draft[Project | DiagramJob]:
    if not isinstance(code, str) or len(code.encode()) > 512 * 1024:
        raise ValueError
    stem = _file_stem(title)
    if base:
        previous = known[base]
        job = previous.job
        if (
            (kind and kind != job.kind)
            or (title and stem != job.title)
            or (inputs is not None and inputs != job.inputs)
        ):
            raise ValueError
        if old:
            target = old.encode()
            if previous.code.count(target) != 1:
                raise ValueError
            data = previous.code.replace(target, code.encode(), 1)
        else:
            data = previous.code + b"\n" + code.encode()
    else:
        if old:
            raise ValueError
        job = (
            DiagramJob(kind="diagram", title=stem, inputs=inputs or [])
            if kind == "diagram"
            else Project.model_validate(
                {
                    "studio": 2,
                    "kind": kind,
                    "title": stem,
                    "inputs": inputs or [],
                    "program": "chat.py",
                }
            )
        )
        data = code.encode()
    if not data.strip() or len(data) > 512 * 1024 or len(job.model_dump_json().encode()) > 24576:
        raise ValueError
    return Draft(job, data)


def _history(room: str, messages: Sequence[Any]) -> dict[str, Draft[Project | DiagramJob]]:
    calls: dict[str, Any] = {}
    known: dict[str, Draft[Project | DiagramJob]] = {}
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                if call["name"] == _NAME and (ident := call.get("id")):
                    calls[ident] = call["args"]
        elif isinstance(message, ToolMessage) and message.name == _NAME:
            args = calls.pop(message.tool_call_id, None)
            if not args or message.status != "success" or not isinstance(message.content, str):
                continue
            try:
                result = json.loads(message.content)
                draft = _apply(known, **args)
                key = draft.key(room)
                if isinstance(result, dict) and result.get("draft") in (
                    key,
                    draft.original_key(room),
                ):
                    key = result["draft"]
                    known[key] = draft
                    if len(known) > 32:
                        del known[next(iter(known))]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return known


def _empty_marker(code: bytes) -> int | None:
    if "○".encode() not in code and "◯".encode() not in code:
        return None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code.decode()).readline):
            if tok.type in (tokenize.STRING, tokenize.FSTRING_MIDDLE) and re.search(
                "[○◯]{2,}", tok.string
            ):
                return tok.start[0]
    except (tokenize.TokenError, IndentationError):
        return None
    return None


def _book_issue(code: bytes) -> str | None:
    if b"colchart" not in code and b"table" not in code:
        return None
    try:
        tree = ast.parse(code.decode())
    except (SyntaxError, ValueError, RecursionError):
        return None

    books: set[str] = set()
    charts = []
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if not isinstance(target, ast.Name):
                    continue
                books.discard(target.id)
                value = statement.value
                if (
                    isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Name)
                    and value.func.id == "Book"
                ):
                    books.add(target.id)
        if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
            continue
        call = statement.value
        method = call.func
        if not (
            isinstance(method, ast.Attribute)
            and isinstance(method.value, ast.Name)
            and method.value.id in books
        ):
            continue
        keys = {kw.arg for kw in call.keywords}
        if method.attr == "colchart" and keys.intersection({"caption", "source"}):
            charts.append(str(call.lineno))
        if (
            method.attr == "table"
            and None not in keys
            and not any(isinstance(a, ast.Starred) for a in call.args)
        ):
            required = ("cols", "header", "rows")[len(call.args) :]
            if not keys.issuperset(required):
                return (
                    f"{call.lineno}번째 줄에 표 인자가 빠졌습니다. "
                    "자동 폭은 table(None, header, rows)로 지정하세요."
                )
    if charts:
        return (
            f"{', '.join(charts[:8])}번째 줄의 colchart는 caption과 source 인자를 받지 않습니다. "
            "제목은 차트 앞의 별도 caption(제목) 호출로, 출처는 차트의 note 인자로 옮기세요."
        )
    return None


def composer(kinds: set[str]):
    @tool
    async def compose_studio_draft(
        code: str,
        kind: str = "",
        title: str = "",
        inputs: list[str] | None = None,
        base: str = "",
        old: str = "",
    ) -> dict:
        """Compose a draft in chat for an attached studio. No file writes or execution.
        For diagram-design PNG, use kind="diagram" with standalone HTML/SVG as code, no inputs.
        Its export command performs self_check and geometry checks together before rendering.
        For Python use kind (xlsx, hwpx, pptx), title without extension, inputs (file names), code.
        Common punctuation in title becomes spaces in the filename. Keep the original
        display title in the document. Save to os.environ["OUTPUT"].
        XLSX uses wb.save(os.environ["OUTPUT"]). In formulas and conditional formatting,
        reference only the top-left cell of a merged range. Verify colour thresholds.
        No LibreOffice. Use one sheet with integers, cell products, vertical SUM and ratios.
        For a long draft, keep each call under 2500 characters to avoid gateway timeouts.
        Continue with only base (last draft ID) and code to append. To replace a unique
        substring also pass old. Wait for each new ID. Call execute_in_skill with the returned
        command only after completing all parts. Publication requires separate approval.
        """
        room, messages = _SCOPE.get()
        try:
            draft = _apply(
                _history(room, messages) if base else {},
                code=code,
                kind=kind,
                title=title,
                inputs=inputs,
                base=base,
                old=old,
            )
            if not room or draft.job.kind not in kinds:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return {
                "error": "초안에 반영하지 않았습니다. 형식과 제목, 초안 ID를 확인하세요. "
                "교체할 문구는 한 곳만 지정하세요. 이전 내용이 요약됐다면 새 초안을 만드세요."
            }
        if draft.job.kind == "xlsx" and (
            b"OUTPUT_PATH" in draft.code
            and b"OUTPUT_PATH =" not in draft.code
            and b"OUTPUT_PATH=" not in draft.code
            or b"save_and_validate(" in draft.code
        ):
            return {
                "error": "LibreOffice와 기본 OUTPUT_PATH 변수가 없습니다. "
                "import os 후 wb.save(os.environ['OUTPUT'])로 저장하세요. "
                "몰디가 수식 결과를 계산하고 검증합니다."
            }
        key = draft.key(room)
        if draft.job.kind == "hwpx":
            issue = _book_issue(draft.code)
            if line := _empty_marker(draft.code):
                issue = f"{line}번째 줄에 빈칸이 있습니다. 값이 없으면 '미정'으로 쓰세요."
            if issue:
                return {
                    "draft": key,
                    "bytes": len(draft.code),
                    "published": False,
                    "next": (f"{issue} 받은 draft를 base로 두고 old와 code로 이 부분만 고치세요."),
                }
        details = {
            "draft": key,
            "bytes": len(draft.code),
            "published": False,
        }
        if isinstance(draft.job, DiagramJob):
            return {
                **details,
                "filename": f"{draft.job.title}.png",
                "before_export": (
                    "저장 전에 요청한 단계와 문구, 순서를 대조하세요. "
                    "추가 설명은 해당 단계와 근거가 일치할 때만 넣으세요. "
                    "부정확하거나 불필요한 문구는 지금 base, old, code로 수정하고 "
                    "마지막 초안의 명령만 실행하세요."
                ),
                "command": (
                    f"python scripts/export_png.py draft-{key} "
                    f'"$OUTPUTS_DIR/{draft.job.title}.png" 2'
                ),
            }
        return {
            **details,
            "command": f"python scripts/prepare.py --input draft-{key}",
            "filename": f"{draft.job.title}.{draft.job.kind}",
        }

    return compose_studio_draft


def diagram_source(value: str, title: str) -> bytes:
    room, messages = _SCOPE.get()
    if not room or not re.fullmatch(r"draft-[g-v]{32}", value):
        raise ValueError("Invalid diagram draft")
    draft = _history(room, messages).get(value.removeprefix("draft-"))
    if not draft or not isinstance(draft.job, DiagramJob) or draft.job.title != title:
        raise ValueError("Unknown diagram source")
    return draft.code


def prepare(slug: str, value: str) -> Draft[Project]:
    room, messages = _SCOPE.get()
    match = re.fullmatch(r"draft-([g-v]{32}|[a-f0-9]{32})(?:-([g-v]{64}|[a-f0-9]{64}))?", value)
    if not match or not room:
        raise ValueError("Invalid studio draft")
    draft = _history(room, messages).get(match[1])
    if draft is None or not isinstance(draft.job, Project) or SKILLS.get(slug) != draft.job.kind:
        raise ValueError("Invalid studio draft")
    return Draft(
        draft.job.model_copy(update={"review": decode_id(match[2]) if match[2] else None}),
        draft.code,
    )
