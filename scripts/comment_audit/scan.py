import argparse
import bisect
import json
import os
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from tree_sitter import Parser, Query, QueryCursor
from tree_sitter_language_pack import get_language

EXTENSIONS = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".cjs": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".cts": "typescript",
    ".sh": "bash",
    ".bash": "bash",
    ".css": "css",
    ".html": "html",
    ".htm": "html",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".sql": "sql",
    ".ini": "ini",
    ".coveragerc": "ini",
    ".fga": "fga",
    ".jsonc": "json",
    ".mmd": "mermaid",
}
NAMED = {
    "Dockerfile": "dockerfile",
    "Makefile": "make",
    ".dockerignore": "gitignore",
    ".prettierignore": "gitignore",
    ".gitignore": "gitignore",
    "CODEOWNERS": "gitignore",
    ".env.example": "dotenv",
    ".npmrc": "ini",
    "tsconfig.json": "json",
}
EXTERNAL = (
    "vendor/",
    "backend/vendor/skillevaluator-1.5.0/skillevaluator/",
    "frontend/public/vendor/",
    "frontend/e2e/fixtures/safe-content-frame/",
    "frontend/src/components/agent-prism/",
)
LOCKS = {"bun.lock", "backend/uv.lock"}
NODES = {
    "sql": ("comment", "marginalia"),
    "javascript": ("comment", "html_comment", "hash_bang_line"),
    "typescript": ("comment", "html_comment", "hash_bang_line"),
    "tsx": ("comment", "html_comment", "hash_bang_line"),
}
JS = {"javascript", "typescript", "tsx"}
DIRECTIVES = {
    "python": r"(?:noqa\b|(?:ruff|flake8|fmt|isort|mypy|pyright|pylint|ty|pragma|nosec|doctest)\s*[:=]|nosec\b|type\s*:|region\b|endregion\b)",
    "js": r"(?:@(?:vitest|jest)-environment(?:-options)?\b|@ts-(?:ignore|expect-error|check|nocheck)\b|(?:eslint-(?:disable(?:-next-line|-line)?|enable|env)|tslint:(?:disable|enable))\b|eslint\s+[-@/\w]+\s*:|(?:prettier|biome|istanbul|c8|v8|vite)-?ignore\b|(?:istanbul|c8|v8)\s+ignore\b|[\#@]\s*(?:__PURE__|__NO_SIDE_EFFECTS__|source(?:Mapping)?URL=)|@vite-ignore\b|(?:webpack|turbopack)[A-Z]\w*\s*:|/[\s]*<(?:reference|amd-module|amd-dependency)\b|@jsx(?:Frag|ImportSource|Runtime)?\b|(?:exported|jshint|jslint)\s)",
    "css": r"(?:stylelint-|prettier-ignore\b|[\#@]\s*sourceMappingURL=|@(?:theme|config)\b)",
    "bash": r"shellcheck\s+",
    "yaml": r"(?:yamllint\s|actionlint\s)",
    "dockerfile": r"(?:(?:syntax|escape|check)\s*=|hadolint\s)",
    "html": r"(?:prettier-ignore\b|\[if\s)",
}


def language_for(path: str) -> str | None:
    if path in LOCKS or path.startswith(EXTERNAL):
        return None
    file = Path(path)
    if path.startswith(".husky/") and not file.suffix:
        return "bash"
    if file.name.endswith(".py.mako"):
        return "python"
    if file.name.endswith(".conf.template"):
        return "nginx"
    return NAMED.get(file.name, EXTENSIONS.get(file.suffix.lower()))


def repo_paths(scopes=()) -> list[str]:
    raw = subprocess.check_output(
        [
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "-z",
            "--",
            *scopes,
        ]
    )
    paths = {os.fsdecode(item) for item in raw.split(b"\0") if item}
    return sorted(
        p for p in paths if language_for(p) and not Path(p).is_symlink() and Path(p).is_file()
    )


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    lang: str
    outer_start: int
    outer_end: int


@cache
def parser_query(lang):
    grammar = get_language(lang)
    nodes = NODES.get(lang, ("comment",))
    query = " ".join(f"({name}) @comment" for name in nodes)
    if lang == "html":
        query += " (raw_text) @embedded"
    return Parser(grammar), Query(grammar, query)


def spans(lang, source, offset=0):
    if lang in {"fga", "nginx", "dotenv"}:
        marker = rb"//" if lang == "fga" else rb"(?<!\S)\#"
        pattern = rb"""'(?:[^']*)'|"(?:\\.|[^"\\])*"|\\.|(?P<comment>""" + marker + rb"[^\r\n]*)"
        for match in re.finditer(pattern, source):
            if match.lastgroup == "comment":
                start, end = offset + match.start(), offset + match.end()
                yield Span(start, end, lang, start, end)
        return
    parser, query = parser_query(lang)
    tree = parser.parse(source)
    captures = QueryCursor(query).captures(tree.root_node)
    for node in captures.get("comment", ()):
        start, end = node.start_byte, node.end_byte
        while end > start and source[end - 1 : end] in {b"\n", b"\r"}:
            end -= 1
        parent = node.parent
        outer_start, outer_end = start, end
        if parent and parent.type == "jsx_expression" and parent.named_child_count == 1:
            outer_start, outer_end = parent.start_byte, parent.end_byte
        yield Span(offset + start, offset + end, lang, offset + outer_start, offset + outer_end)
    for node in captures.get("embedded", ()):
        parent = node.parent
        if not parent:
            continue
        if parent.type == "style_element":
            embed = "css"
        else:
            attrs = parent.named_children[0].named_children
            values = {}
            for attr in attrs:
                if attr.type == "attribute":
                    key, *tail = attr.named_children
                    if tail:
                        value = tail[-1]
                        values[source[key.start_byte : key.end_byte].lower()] = (
                            source[value.start_byte : value.end_byte].strip(b"\"'").lower()
                        )
            kind = values.get(b"type", b"").split(b";", 1)[0]
            if kind not in {
                b"",
                b"module",
                b"text/javascript",
                b"application/javascript",
                b"text/ecmascript",
                b"application/ecmascript",
            }:
                continue
            embed = "javascript"
        yield from spans(embed, source[node.start_byte : node.end_byte], offset + node.start_byte)


def protected_reason(span, text, line):
    if line == 1 and span.start == 0 and text.startswith("#!"):
        return "interpreter"
    if re.search(
        r"(?:\bSPDX-(?:License-Identifier|FileCopyrightText):|\bcopyright\s+\S|@license\b|@preserve\b)",
        text,
        re.IGNORECASE,
    ):
        return "attribution"
    body = re.sub(r"^(?://|/\*+|<!--|#|--|;)\s*", "", text)
    if span.lang == "python" and line <= 2 and re.match(r"^#[^\n]*?coding[:=]\s*[-\w.]+", text):
        return "encoding"
    if span.lang in JS and re.match(r"/\*\s*globals?\s", text):
        return "tool directive"
    pattern = DIRECTIVES.get("js" if span.lang in JS else span.lang)
    if span.lang == "python" and re.search(
        r"#\s*(?:noqa\b|type:\s*ignore\b|pragma:\s*no cover\b)", text
    ):
        return "tool directive"
    if pattern and re.match(pattern, body):
        return "tool directive"
    if span.lang == "mermaid" and text.startswith("%%{"):
        return "diagram directive"
    if span.lang in JS and text.startswith("/**"):
        if re.search(
            r"@(?:deprecated|internal|public|private|protected|packageDocumentation)\b",
            text,
        ):
            return "API metadata"
        if span.lang == "javascript" and re.search(
            r"@(?:param|return[s]?|type|typedef|template|satisfies|import|overload|implements|extends|this|property|callback)\b",
            text,
        ):
            return "JSDoc type"
    return ""


def scan_file(path: str, source: bytes) -> list[dict]:
    lang = language_for(path)
    if not lang:
        return []
    starts = [0, *(m.end() for m in re.finditer(b"\n", source))]
    items = sorted(spans(lang, source), key=lambda x: x.start)
    records = []
    covered = defaultdict(list)
    metadata_end = -1
    for i, item in enumerate(items):
        start = bisect.bisect_right(starts, item.start)
        end = bisect.bisect_right(starts, item.end - 1)
        text = source[item.start : item.end].decode("utf-8")
        reason = protected_reason(item, text, start)
        if lang == "python" and text == "# /// script":
            block = re.match(
                rb"\# /// script\r?\n(?:\#(?: [^\r\n]*)?\r?\n)*?\# ///(?=\r?\n|$)",
                source[item.start :],
            )
            if block:
                metadata_end = item.start + block.end()
        if item.end <= metadata_end:
            reason = "script metadata"
        if path.startswith("backend/app/seed/system_skill_packages/"):
            reason = "versioned package content"
        records.append(
            {
                "path": path,
                "start": start,
                "end": end,
                "text": text,
                "protected": reason,
                "start_byte": item.start,
                "end_byte": item.end,
                "whole_lines": [],
            }
        )
        if not reason:
            first = bisect.bisect_right(starts, item.outer_start)
            last = bisect.bisect_right(starts, item.outer_end - 1)
            for number in range(first, last + 1):
                covered[number].append((item.outer_start, item.outer_end, i))
    for number, segments in covered.items():
        pos = starts[number - 1]
        stop = starts[number] if number < len(starts) else len(source)
        for begin, end, index in segments:
            if source[pos : max(pos, begin)].strip():
                break
            pos = min(stop, max(pos, end))
        else:
            if not source[pos:stop].strip():
                records[index]["whole_lines"].append(number)
    return records


def main():
    parser = argparse.ArgumentParser(
        description="Inventory first-party source comments as JSON lines."
    )
    parser.add_argument("paths", nargs="*", help="Git pathspecs relative to the repository root")
    args = parser.parse_args()
    for path in repo_paths(args.paths):
        for record in scan_file(path, Path(path).read_bytes()):
            print(json.dumps(record, ensure_ascii=False))


if __name__ == "__main__":
    main()
