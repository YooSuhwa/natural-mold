"""Audit Rooms provenance references in shipped frontend source with Python alone.

--list prints the observed expressions for review. Each entry in the adjacent JSON
file records a Rooms decision. Keep declarations/transport, UI gates and queue input
sources distinct: only the backend can authorize a hidden conversation.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

MANIFEST = Path(__file__).with_suffix(".json")
ROOT = Path(__file__).resolve().parents[2]
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cts", ".cjs"}
# Strong sentinel names may travel through aliases, sets, a switch or a type union.
# Lower-case channel names also name models, screens and commands. Match them in source context.
SENTINEL = re.compile(
    r"""\b(?:conversation_source|conversationSource|run_path|runPath|runSource|run_source|
             INDEPENDENT_JOB_SOURCE|DEDICATED_CHAT_SOURCES|PRIVATE_CHAT_SOURCES|ROOM_SOURCE|
             independentJobSource|dedicatedChatSources|privateChatSources|roomSource)\b
        |['"](?:CHAT|ui|independent_job|agent_builder|assistant_edit|workflow_editor|settings_test)['"]
        |[?&]source=CHAT\b
        |\b(?:conversation|run|history|envelope|trace|request)\s*(?:\?\.|\.)\s*source\b""",
    re.VERBOSE,
)
SOURCE_FIELD = re.compile(
    r"\b(?:source|origin|ApprovalSource|ConversationSource|RunSource)\b"
)
SOURCE_ALIAS = re.compile(
    r"\b(?:const|let)\s+(\w+)\s*=\s*[\w?.]*"
    r"(?:\.source|\.conversation_source|\.run_path|\.runPath)\b"
)
SOURCE_BRANCH = re.compile(
    r"\bswitch\s*\([^)]*\b(?:source|origin|run_path)\b[^)]*\)"
    r"|\b(?:type|const)\s+\w*(?:sources?|origins?|runpaths?)\s*=",
    re.IGNORECASE,
)
CONTEXT_VALUE = re.compile(
    r"""['"](?:chat|room|draft|side_chat|api|trigger|subagent|channel|workflow)['"]"""
)
WIRE_SOURCE = re.compile(
    r"\binterface\s+(ConversationRun|RunStatusView|DebugTraceSummary|ApprovalView)\s*\{"
    r"[^}]*?^\s*(source\??:[^\n]+)",
    re.MULTILINE,
)
# Mask comments without interpreting comment delimiters inside string literals.
STRINGS_AND_COMMENTS = re.compile(
    r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*[\s\S]*?\*/"""
)
OPERATOR_EDGE = re.compile(r"(?:[!=]==?|\?\?|\?\.|\.)\s*$")
OPERATOR_START = re.compile(r"^(?:[!=]==?|\?\?|\?\.|\.)")


def scan_source(source: str) -> Counter[str]:
    """Snapshot source expressions. Preserve both operand and operator across line breaks."""
    if (
        not SENTINEL.search(source)
        and not CONTEXT_VALUE.search(source)
        and not WIRE_SOURCE.search(source)
    ):
        return Counter()
    code = STRINGS_AND_COMMENTS.sub(
        lambda m: "\n" * m[0].count("\n") if m[0].startswith(("//", "/*")) else m[0],
        source,
    )
    # A changed predicate must produce a different entry even if its path/count stays fixed.
    lines: list[str] = []
    for line in code.splitlines():
        line = line.strip()
        if not line:
            continue
        if lines and (OPERATOR_EDGE.search(lines[-1]) or OPERATOR_START.match(line)):
            lines[-1] += " " + line
        else:
            lines.append(line)
    expressions = [
        f"{name}.{field.strip()}" for name, field in WIRE_SOURCE.findall(code)
    ]
    aliases = set(SOURCE_ALIAS.findall(code))
    declaration = ""
    for line in lines:
        if not line.startswith(("| ", "'", '"')):
            declaration = line
        if SENTINEL.search(line):
            expressions.append(line)
            continue
        if not CONTEXT_VALUE.search(line):
            continue
        source_case = line.startswith("case ") and SOURCE_BRANCH.search(code)
        source_union = line.startswith(("| ", "'", '"')) and SOURCE_BRANCH.search(
            declaration
        )
        if (
            source_case
            or source_union
            or SOURCE_FIELD.search(line)
            or aliases.intersection(re.findall(r"\w+", line))
        ):
            expressions.append(line)
    return Counter(expressions)


def discover(root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    for path in sorted((root / "frontend/src").rglob("*")):
        if path.suffix not in SUFFIXES or {"__tests__", "__mocks__"}.intersection(
            path.parts
        ):
            continue
        if ".test." in path.name or ".spec." in path.name:
            continue
        name = path.relative_to(root).as_posix()
        for expression, count in scan_source(path.read_text()).items():
            counts[f"{name} :: {expression}"] = count
    return counts


def inventory(root: Path, manifest: Path = MANIFEST) -> dict[str, str]:
    reviews = json.loads(manifest.read_text())
    decisions = {}
    expected: Counter[str] = Counter()
    for record in reviews:
        if not record["rooms"].strip():
            raise ValueError(f"Missing Rooms expectation: {record}")
        key = f"{record['file']} :: {record['expression']}"
        if key in decisions:
            raise ValueError(f"Duplicate frontend source review: {key}")
        decisions[key] = record["rooms"]
        count = record.get("count", 1)
        if type(count) is not int or count < 1:
            raise ValueError(f"Invalid frontend source count: {key}")
        expected[key] = count
    actual = discover(root)
    if actual != expected:
        drift = [f"added {key} x{n}" for key, n in (actual - expected).items()]
        drift += [f"missing {key} x{n}" for key, n in (expected - actual).items()]
        raise ValueError("Frontend source inventory changed:\n" + "\n".join(drift))
    return decisions


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list:
        for entry, count in discover(ROOT).items():
            print(f"{entry} (x{count})")
    else:
        try:
            print(f"Reviewed {len(inventory(ROOT))} frontend source expressions.")
        except ValueError as error:
            parser.exit(1, f"{error}\n")
