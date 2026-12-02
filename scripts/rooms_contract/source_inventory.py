"""Review the Rooms source matrix against production Python and TypeScript.

Run with Python 3.12+ from any directory. --list regenerates TSV rows, preserving
reviewed expectations and marking new expressions REVIEW. Keep the manifest
legend and assign a Rooms expectation before accepting the generated diff.
The inventory is a design contract. The private route and worker matrices exercise
distinct runtime authority checks.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import re
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .source_inventory_frontend import inventory as frontend_inventory
    from .source_inventory_switches import SWITCHES
else:
    from source_inventory_frontend import inventory as frontend_inventory
    from source_inventory_switches import SWITCHES

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path(__file__).with_suffix(".tsv")
CONVERSATION_SOURCES = {
    "INDEPENDENT_JOB_SOURCE",
    "DEDICATED_CHAT_SOURCES",
    "PRIVATE_CHAT_SOURCES",
    "ROOM_SOURCE",
    "AGENT_BUILDER_SOURCE",
    "ASSISTANT_EDIT_SOURCE",
    "SETTINGS_TEST_SOURCE",
    "WORKFLOW_EDIT_SOURCE",
}
PROVENANCE_NAMES = {
    "run_source",
    "run_path",
    "conversation_source",
    "origin_run_path",
    "_HUMAN_STARTED",
    "RUN_SOURCES",
    "_RUN_SOURCES",
}
CONVERSATION_VALUES = {"ui", "room", "draft", "independent_job", "side_chat"}
PATH_VALUES = {"chat", "trigger", "workflow", "channel", "subagent", "api"}
EXECUTION_VALUES = PATH_VALUES | {"edit", "regenerate", "resume", "start"}
SOURCE_MODULES = {
    "agent_runtime/identity.py",
    "agent_runtime/memory_paths.py",
    "approvals/service.py",
    "approvals/tool_modes.py",
    "authz/principal.py",
    "authz/tuple_types.py",
    "credentials/run_subject.py",
    "models/approval_request.py",
    "services/agent_execution_acceptance.py",
    "services/agent_invocation_service.py",
    "services/authorized_runtime.py",
    "tenancy/attribution.py",
}
MAPPING_NAMES = {
    "_SOURCES",
    "_ACCESS",
    "_TOOL_SOURCES",
    "_RUN_SOURCES",
    "RUN_SOURCES",
    "_HUMAN_STARTED",
    "PATHS",
}
DECLARATIONS = MAPPING_NAMES | {
    "ApprovalSource",
    "APPROVAL_SOURCES",
    "InvocationSource",
    "ExecutionSource",
    "RunSource",
    "EnvelopeKind",
    "RunPath",
    "Path",
}
SQL_PREDICATES = {
    "in_",
    "not_in",
    "notin_",
    "is_",
    "is_not",
    "isnot",
    "any_",
    "contains",
}


@dataclass(frozen=True)
class Site:
    file: str
    scope: str
    expression: str
    node: ast.AST
    switch_expectation: str | None = None

    @property
    def key(self) -> str:
        return f"{self.file}\t{self.scope}\t{self.expression}"


def name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def selectors(node: ast.AST) -> tuple[set[str], set[str]]:
    nodes = list(ast.walk(node))
    names = {name(n) for n in nodes}
    values = {
        n.value
        for n in nodes
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    for n in nodes:
        if (
            isinstance(n, ast.Call)
            and name(n.func) == "getattr"
            and len(n.args) >= 2
            and isinstance(n.args[1], ast.Constant)
            and isinstance(n.args[1].value, str)
        ):
            names.add(n.args[1].value)
        if (
            isinstance(n, ast.Subscript)
            and isinstance(n.slice, ast.Constant)
            and isinstance(n.slice.value, str)
        ):
            names.add(n.slice.value)
        if (
            isinstance(n, ast.Call)
            and name(n.func) == "get"
            and n.args
            and isinstance(n.args[0], ast.Constant)
            and isinstance(n.args[0].value, str)
        ):
            names.add(n.args[0].value)
    return names, values


def concerns_origin(node: ast.AST, file: str, aliases: set[str]) -> bool:
    names, values = selectors(node)
    if (
        names & (CONVERSATION_SOURCES | PROVENANCE_NAMES | aliases)
        or "CHAT" in names | values
    ):
        return True
    if "ui" in values or ("room" in values and "source" in names):
        return True
    if "source" in names:
        if file in SOURCE_MODULES or values & (CONVERSATION_VALUES | EXECUTION_VALUES):
            return True
        if any(
            isinstance(n, ast.Attribute)
            and n.attr == "source"
            and name(n.value) in {"Conversation", "conv", "conversation"}
            for n in ast.walk(node)
        ):
            return True
    if "path" in names and (values & PATH_VALUES or file == "approvals/tool_modes.py"):
        return True
    return bool(file in SOURCE_MODULES and names & MAPPING_NAMES)


def contextual_predicate(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST:
    # Preserve switching AND to OR or dropping negation around a predicate.
    while parent := parents.get(node):
        if (
            isinstance(parent, (ast.BoolOp, ast.UnaryOp))
            or isinstance(parent, ast.Call)
            and name(parent.func) in {"and_", "or_", "not_"}
            or isinstance(parent, ast.BinOp)
            and isinstance(parent.op, (ast.BitAnd, ast.BitOr))
        ):
            node = parent
        else:
            break
    return node


def source_collection(node: ast.AST | None) -> bool:
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return False
    names, values = selectors(node)
    return bool(names & CONVERSATION_SOURCES or values & {"ui", "CHAT"})


def discover_file(file: str, source: str, switches: dict | None = None) -> list[Site]:
    tree = ast.parse(source)
    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(
                a.asname
                for a in node.names
                if a.asname and a.name in CONVERSATION_SOURCES | PROVENANCE_NAMES
            )
        elif isinstance(node, ast.Assign) and (
            source_collection(node.value)
            or name(node.value) in CONVERSATION_SOURCES | PROVENANCE_NAMES
            or isinstance(node.value, ast.Attribute)
            and node.value.attr == "source"
            and name(node.value.value)
            in {"conv", "conversation", "run", "Conversation", "ConversationRun"}
            or isinstance(node.value, ast.Constant)
            and node.value.value in {"ui", "CHAT", "room"}
        ):
            aliases.update(
                name(target)
                for target in node.targets
                if isinstance(target, ast.Name) and name(target) != "source"
            )

    sites: dict[ast.AST, Site] = {}
    switches = switches or {}

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        qualified = ".".join(scope) or "<module>"
        selected = None
        override = None
        expected = None
        if (
            isinstance(node, ast.Subscript)
            and name(node.value) == "Literal"
            and selectors(node)[1] & {"ui", "CHAT"}
        ):
            selected = node
        elif isinstance(node, ast.Compare) and concerns_origin(node, file, aliases):
            selected = contextual_predicate(node, parents)
        elif isinstance(node, (ast.If, ast.IfExp, ast.While, ast.Assert)):
            # A helper may decide the path without an inline equality (e.g.
            # `not protects_storage_path(cfg.run_path)`).
            if concerns_origin(node.test, file, aliases):
                selected = node.test
            elif (
                isinstance(node, ast.IfExp)
                and isinstance(node.orelse, ast.Constant)
                and node.orelse.value in {"CHAT", "chat"}
            ):
                selected = node
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            fallback = node.values[-1]
            if isinstance(fallback, ast.Constant) and fallback.value in {
                "CHAT",
                "chat",
            }:
                selected = node
        elif isinstance(node, ast.Call) and any(
            isinstance(arg, ast.Constant) and arg.value == "CHAT" for arg in node.args
        ):
            selected = node
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                node.func.attr == "require"
                and name(node.func.value) == "AgentRunSource"
            ):
                selected = node
            elif node.func.attr in SQL_PREDICATES and concerns_origin(
                node, file, aliases
            ):
                selected = contextual_predicate(node, parents)
            elif node.func.attr == "get" and (
                name(node.func.value) in MAPPING_NAMES
                and file in SOURCE_MODULES
                or any(
                    isinstance(n, ast.Constant) and n.value in {"chat", "CHAT"}
                    for n in node.args[1:]
                )
            ):
                selected = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.TypeAlias)):
            target = (
                node.targets[0]
                if isinstance(node, ast.Assign)
                else (node.name if isinstance(node, ast.TypeAlias) else node.target)
            )
            if (
                name(target) in CONVERSATION_SOURCES
                or isinstance(node, ast.Assign)
                and name(target) == "run_path"
                or source_collection(node.value)
                or file in SOURCE_MODULES
                and name(target) in DECLARATIONS | {"CHAT"}
                or name(target) in {"source", "run_path", "run_source"}
                and node.value is not None
                and isinstance(node.value, (ast.Constant, ast.Dict, ast.Call))
                and selectors(node.value)[1] & (CONVERSATION_VALUES | {"CHAT", "chat"})
            ):
                selected = node
        elif isinstance(node, ast.keyword) and node.arg in {
            "source",
            "run_source",
            "run_path",
        }:
            if (
                node.arg == "run_path"
                or isinstance(node.value, ast.Constant)
                and node.value.value in CONVERSATION_VALUES | {"CHAT", "chat"}
                or name(node.value) in CONVERSATION_SOURCES | {"CHAT"}
            ):
                selected = node
        elif isinstance(node, ast.Return) and (
            isinstance(node.value, ast.Attribute)
            and node.value.attr == "CHAT"
            or isinstance(node.value, ast.Constant)
            and node.value.value in PATH_VALUES | {"CHAT"}
            and (file in SOURCE_MODULES or "source" in qualified or "path" in qualified)
        ):
            selected = node
        elif isinstance(node, ast.match_case) and isinstance(
            match_owner := parents.get(node), ast.Match
        ):
            subject = match_owner.subject
            if concerns_origin(subject, file, aliases) or concerns_origin(
                node.pattern, file, aliases
            ):
                selected = node.pattern
                override = (
                    f"match {ast.unparse(subject)} case {ast.unparse(node.pattern)}"
                )
        elif (
            isinstance(node, ast.Subscript)
            and file in SOURCE_MODULES
            and name(node.value) in MAPPING_NAMES
        ):
            selected = node
        if (file, qualified) in switches and isinstance(
            node, (ast.expr, ast.stmt, ast.keyword)
        ):
            spelling = ast.unparse(node)
            if spelling in switches[file, qualified]:
                selected, override, expected = (
                    node,
                    spelling,
                    switches[file, qualified][spelling],
                )
        if selected is not None and (selected not in sites or expected):
            expression = override or ast.unparse(selected)
            sites[selected] = Site(file, qualified, expression, selected, expected)
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                positional = node.args.posonlyargs + node.args.args
                defaults = list(
                    zip(
                        positional[len(positional) - len(node.args.defaults) :],
                        node.args.defaults,
                    )
                )
                defaults += list(zip(node.args.kwonlyargs, node.args.kw_defaults))
                for arg, default in defaults:
                    if (
                        arg.arg not in {"run_source", "run_path", "source"}
                        or default is None
                    ):
                        continue
                    if selectors(default)[1] & (
                        CONVERSATION_VALUES | PATH_VALUES | {"CHAT"}
                    ):
                        sites[default] = Site(
                            file,
                            ".".join(scope),
                            f"{arg.arg}={ast.unparse(default)}",
                            default,
                        )
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ())
    return sorted(sites.values(), key=lambda site: site.key)


def discover(root: Path, switches: dict | None = None) -> list[Site]:
    if switches is None:
        switches = SWITCHES
    app = root / "backend/app"
    # These terms cover every grammar rule above. Most application modules have
    # neither a conversation selector nor a run origin, so avoid parsing those.
    relevant = re.compile(
        r"source|run_path|['\"](?:ui|CHAT|chat|room)['\"]|CHAT_SOURCES|JOB_SOURCE",
        re.IGNORECASE,
    )
    sites: list[Site] = []
    switch_files = {file for file, _ in switches}
    for path in sorted(app.rglob("*.py")):
        file = path.relative_to(app).as_posix()
        source = path.read_text()
        if file in switch_files or file in SOURCE_MODULES or relevant.search(source):
            sites.extend(discover_file(file, source, switches))
    return sites


def read_manifest(
    path: Path = MANIFEST,
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    policies, rows = {}, []
    for line in path.read_text().splitlines():
        if not line or line.startswith("# "):
            continue
        if line.startswith("@"):
            key, meaning = line[1:].split("\t", 1)
            if key in policies or not meaning.strip():
                raise ValueError(f"Invalid policy {key}")
            policies[key] = meaning
        else:
            site, policy = line.rsplit("\t", 1)
            if policy not in policies:
                raise ValueError(f"Unreviewed policy for {site}: {policy}")
            rows.append((site, policy))
    return policies, rows


def differences(expected: list[str], actual: list[str]) -> str:
    return "\n".join(
        difflib.unified_diff(
            sorted(expected),
            sorted(actual),
            fromfile="reviewed",
            tofile="source",
            lineterm="",
        )
    )


def verify(root: Path = ROOT) -> list[Site]:
    sites = discover(root, SWITCHES)
    _, rows = read_manifest()
    error = differences([key for key, _ in rows], [site.key for site in sites])
    if error:
        raise ValueError(f"Review Rooms source matrix changes:\n{error}")
    actual_switches = {
        (s.file, s.scope, s.expression, s.switch_expectation)
        for s in sites
        if s.switch_expectation
    }
    required_switches = {
        (file, scope, expr, policy)
        for (file, scope), values in SWITCHES.items()
        for expr, policy in values.items()
    }
    if missing := required_switches - actual_switches:
        raise ValueError(f"Implicit Rooms switches changed: {sorted(missing)}")
    by_key = dict(rows)
    for site in sites:
        if (by_key[site.key] == "switch") != bool(site.switch_expectation):
            raise ValueError(f"Implicit switch expectation missing: {site.key}")
    return sites


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list",
        action="store_true",
        help="regenerate backend TSV body; unreviewed discoveries are marked REVIEW",
    )
    args = parser.parse_args()
    if args.list:
        _, rows = read_manifest()
        known = dict(rows)
        for site in discover(ROOT):
            print(f"{site.key}\t{known.get(site.key, 'REVIEW')}")
        return
    try:
        sites = verify()
        frontend = frontend_inventory(ROOT)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(
        f"Reviewed {len(sites)} Python sites in {len({s.file for s in sites})} files and {len(frontend)} frontend entries."
    )


if __name__ == "__main__":
    main()
