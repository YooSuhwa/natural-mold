"""Compare live worker and recovery handoffs with the Rooms source inventory."""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path

from .system_continuations import ENTRIES as CONTINUATIONS
from .system_inventory import ENTRIES as EXECUTION
from .system_inventory import POLICIES

ENTRIES = EXECUTION | CONTINUATIONS

# Find callers throughout backend/app. Include callbacks passed to a queue/registry,
# imported aliases and the string-based queue facade. Keep common generic names
# such as "claim" local to the named source entries.
HANDOFFS = frozenset(
    {
        "dispatch_next_for_conversation",
        "launch_claimed_input",
        "launch_claimed_input_here",
        "enqueue_run",
        "enqueue_stored_run",
        "start_conversation_run",
        "claim_next_input",
        "recover_conversation_queue",
        "recover_stale_chat_runs",
        "recover_ag_ui_deliveries",
        "dispatch_ag_ui_run",
        "dispatch_ag_ui_run_here",
        "resume_conversation",
        "recover_task_results",
        "recover_waiting",
        "recover_replies",
        "reply_after_run",
        "deliver_after_run",
        "settle_reclaimed",
        "recover_independent_job_approvals",
        "resume_finished_chats",
        "recover_goal_attempts",
        "recover_terminal_steers",
    }
)


def scope_nodes(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """Walk one lexical scope. Nested functions and classes get their own identity."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def module_symbols(tree: ast.Module, module: str) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}

    def visit(body: list[ast.stmt], scope: str, inherited: dict[str, str]) -> None:
        nodes = list(scope_nodes(body))
        aliases = inherited.copy()
        for node in nodes:
            if isinstance(node, ast.ImportFrom):
                aliases.update({alias.asname or alias.name: alias.name for alias in node.names})
        symbols: set[str] = set()
        for node in nodes:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                symbols.add(aliases.get(node.id, node.id))
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                symbols.add(node.attr)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                index = {"facade_attr": 0, "getattr": 1}.get(node.func.id)
                if index is not None and index < len(node.args):
                    value = node.args[index]
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        symbols.add(value.value)
            if isinstance(node, ast.Call) and (
                (
                    isinstance(node.func, ast.Name)
                    and aliases.get(node.func.id, node.func.id) == "JobType"
                )
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "JobType")
            ):
                named = {kw.arg: kw.value for kw in node.keywords}
                job_type = node.args[0] if node.args else named.get("name")
                handler = node.args[1] if len(node.args) > 1 else named.get("handler")
                if job_type is None or handler is None:
                    symbols.add("job:unknown")
                else:
                    symbols.add(f"job:{ast.unparse(job_type)}/{ast.unparse(handler)}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(node.body, f"{scope}.{node.name}", aliases)
        found[scope] = symbols

    visit(tree.body, module, {})
    return found


def inspect_app(app: Path) -> dict[str, set[str]]:
    modules = set()
    for owner in ENTRIES:
        parts = owner.split(".")
        modules.update(".".join(parts[:end]) for end in range(1, len(parts)))
    result: dict[str, set[str]] = {}
    for path in sorted(app.rglob("*.py")):
        module = ".".join(path.relative_to(app).with_suffix("").parts)
        source = path.read_text(encoding="utf-8")
        if module in modules or "JobType" in source or any(name in source for name in HANDOFFS):
            result.update(module_symbols(ast.parse(source, filename=str(path)), module))
    return result


def violations(
    observed: Mapping[str, set[str]], expected: Mapping[str, tuple[str, ...]] = ENTRIES
) -> list[str]:
    errors: list[str] = []
    for owner, (policy, hooks, *_) in expected.items():
        if policy not in POLICIES or not hooks.split():
            errors.append(f"{owner}: missing room decision or baseline hooks")
        if owner not in observed:
            errors.append(f"{owner}: entry no longer exists")
            continue
        missing = set(hooks.split()) - observed[owner]
        if missing:
            errors.append(f"{owner}: missing {', '.join(sorted(missing))}")
    for owner, symbols in observed.items():
        reviewed = expected[owner][1].split() if owner in expected else ()
        boundaries = (symbols & HANDOFFS) | {name for name in symbols if name.startswith("job:")}
        unknown = boundaries.difference(reviewed)
        if unknown:
            errors.append(f"{owner}: unclassified {', '.join(sorted(unknown))}")
    return errors
