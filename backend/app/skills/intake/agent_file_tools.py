from __future__ import annotations

import io
from collections.abc import Iterable
from itertools import islice
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field
from wcmatch import glob as wcglob

from app.agent_runtime.filesystem_permissions import (
    UnsafeFilesystemPath,
    canonicalize_virtual_path,
    validate_search_pattern,
)
from app.agent_runtime.sandbox_contract import valid_output_name
from app.skills.package_hash import PackageHashError, canonical_path

if TYPE_CHECKING:
    from .agent_workspace import TrialWorkspace


class _Args(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _List(_Args):
    path: str = "/"


class _Read(_Args):
    file_path: str
    offset: int = Field(default=0, ge=0, le=2**31 - 1)
    limit: int = Field(default=2000, ge=1, le=2**31 - 1)


class _Glob(_List):
    pattern: str = Field(min_length=1, max_length=512)


class _Grep(_List):
    pattern: str = Field(min_length=1, max_length=2048)
    glob: str | None = Field(default=None, min_length=1, max_length=512)


class _Write(_Args):
    file_path: str
    content: str


class _Edit(_Args):
    file_path: str
    old_string: str = Field(min_length=1)
    new_string: str
    replace_all: bool = False


_TOOLS = {
    "ls": (_List, "List files and directories at a virtual absolute path."),
    "read_file": (_Read, "Read a UTF-8 file by absolute path. Offset counts lines from zero."),
    "glob": (_Glob, "List files matching a glob relative to path. Use ** for subdirectories."),
    "grep": (_Grep, "Find a literal string in UTF-8 files under path. Optionally filter by glob."),
    "write_file": (_Write, "Create a UTF-8 file under /outputs. Use edit_file to change a file."),
    "edit_file": (_Edit, "Replace exact text in a UTF-8 file under /outputs."),
}
_LIMIT = 7680
_TRUNCATED = "\n[결과가 길어 일부만 표시합니다.]"


def schemas() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": schema.model_json_schema(),
            },
        }
        for name, (schema, description) in _TOOLS.items()
    ]


def _matcher(pattern: str | None):
    if pattern is None:
        return None
    try:
        validate_search_pattern(pattern)
    except UnsafeFilesystemPath:
        raise PermissionError from None
    try:
        return wcglob.compile(pattern.lstrip("/"), flags=wcglob.GLOBSTAR | wcglob.BRACE, limit=64)
    except Exception:
        raise ValueError from None


def _roots(workspace: TrialWorkspace) -> set[str]:
    roots = {"/", "/outputs", "/inputs"}
    if workspace.has_skill:
        roots.update({"/skills", f"/skills/{workspace.slug}"})
    return roots


def validate(workspace: TrialWorkspace, name: str, args: dict) -> str:
    if name not in _TOOLS:
        raise PermissionError
    parsed = _TOOLS[name][0].model_validate(args)
    if isinstance(parsed, _List):
        raw = parsed.path
        if not parsed.path:
            raise ValueError
        if isinstance(parsed, _Glob):
            _matcher(parsed.pattern)
        elif isinstance(parsed, _Grep):
            _matcher(parsed.glob)
    else:
        raw = parsed.file_path
    try:
        path = canonicalize_virtual_path(raw)
        if not isinstance(parsed, _List) and path != raw:
            raise PermissionError
        if path != "/" and canonical_path(path[1:]) != path[1:]:
            raise PermissionError
    except (UnsafeFilesystemPath, PackageHashError):
        raise PermissionError from None
    if isinstance(parsed, (_Write, _Edit)):
        if not path.startswith("/outputs/") or not all(
            valid_output_name(part) for part in path.split("/")[2:]
        ):
            raise PermissionError
    elif path not in _roots(workspace) and not (
        path.startswith(("/inputs/", "/outputs/"))
        or workspace.has_skill
        and path.startswith(f"/skills/{workspace.slug}/")
    ):
        raise PermissionError
    return path


def _virtual_files(workspace: TrialWorkspace) -> dict[str, bytes]:
    return {
        **{f"/inputs/{name}": body for name, body in workspace.inputs.items()},
        **{f"/outputs/{name}": body for name, body in workspace.outputs.items()},
        **{f"/skills/{workspace.slug}/{name}": body for name, body in workspace.skill.items()},
    }


def _text(raw: bytes) -> str:
    if b"\x00" in raw:
        raise ValueError
    return raw.decode("utf-8")


def _search(
    name: str, root: str, args: dict, paths: dict[str, bytes], roots: set[str]
) -> Iterable[tuple[str, str, str]]:
    prefix = root.rstrip("/") + "/"
    if name == "read_file":
        lines = io.StringIO(_text(paths[root]))
        start = args.get("offset", 0)
        yield root, "", "".join(islice(lines, start, start + args.get("limit", 2000)))
        return
    if name == "ls":
        names = {path for path in roots if path != "/" and str(PurePosixPath(path).parent) == root}
        entries = set()
        for path in paths:
            if path.startswith(prefix):
                part, sep, _ = path[len(prefix) :].partition("/")
                if sep:
                    names.add(prefix + part)
                else:
                    entries.add(path)
        if root not in roots and not (entries or names):
            raise ValueError
        for path in sorted(names | entries):
            yield path, path + ("/" if path in names else ""), ""
        return
    glob = args["pattern"] if name == "glob" else args.get("glob")
    matcher = _matcher(glob)
    for path, raw in sorted(paths.items()):
        if not path.startswith(prefix) and path != root:
            continue
        relative = path.removeprefix(prefix) if glob and "/" in glob else PurePosixPath(path).name
        if matcher and not matcher.match(relative):
            continue
        if name == "glob":
            yield path, path, ""
            continue
        try:
            text = _text(raw)
        except ValueError:
            continue
        for line_number, line in enumerate(io.StringIO(text), 1):
            if args["pattern"] in line:
                yield path, f"{path}:{line_number}:", line.rstrip("\r\n")


def _render(results: Iterable[tuple[str, str, str]], access: dict) -> str:
    content = bytearray()
    for path, prefix, body in results:
        remaining = _LIMIT - len(_TRUNCATED.encode()) - len(content)
        tag = (("\n" if content else "") + prefix).encode()
        if len(tag) > remaining:
            return content.decode() + _TRUNCATED
        content.extend(tag)
        encoded = body.encode()
        visible = encoded[: remaining - len(tag)].decode(errors="ignore").encode()
        content.extend(visible)
        access["items"].append({"path": path, "body_bytes": len(visible)})
        if len(encoded) != len(visible):
            return content.decode() + _TRUNCATED
    return content.decode()


def _write(workspace: TrialWorkspace, path: str, name: str, args: dict) -> str:
    from .agent_workspace import output_limit

    relative = path.removeprefix("/outputs/")
    outputs = workspace.outputs
    if name == "write_file":
        if relative in outputs:
            raise ValueError
        content = args["content"]
    else:
        original = _text(outputs[relative])
        old, new = args["old_string"], args["new_string"]
        count = original.count(old)
        if not count or (count > 1 and not args.get("replace_all")):
            raise ValueError
        if len(original) + count * (len(new) - len(old)) > output_limit():
            raise ValueError
        content = original.replace(old, new)
    raw = content.encode()
    if len(raw) > output_limit() or b"\x00" in raw:
        raise ValueError
    outputs[relative] = raw
    workspace.replace_outputs(outputs)
    return "파일을 저장했습니다."


def invoke(workspace: TrialWorkspace, name: str, args: dict) -> tuple[str, dict]:
    access = {"tool": name, "root": "/", "outcome": "ok", "items": []}
    try:
        path = access["root"] = validate(workspace, name, args)
        if name in {"write_file", "edit_file"}:
            return _write(workspace, path, name, args), access
        results = _search(name, path, args, _virtual_files(workspace), _roots(workspace))
        return _render(results, access), access
    except PermissionError:
        return "허용된 폴더를 확인해 주세요.", {**access, "outcome": "denied", "items": []}
    except (KeyError, ValueError):
        return "경로와 파일 내용, 입력값을 확인해 주세요.", {
            **access,
            "outcome": "error",
            "items": [],
        }
