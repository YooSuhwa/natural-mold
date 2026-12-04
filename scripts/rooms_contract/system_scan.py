"""Compare live worker and recovery handoffs with the Rooms source inventory."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from importlib.util import resolve_name
from pathlib import Path

from .system_connections import ENTRIES as CONNECTIONS
from .system_connections import HANDOFFS as CONNECTION_HANDOFFS
from .system_continuations import ENTRIES as CONTINUATIONS
from .system_controls import ENTRIES as CONTROLS
from .system_controls import HANDOFFS as CONTROL_HANDOFFS
from .system_inventory import ENTRIES as EXECUTION
from .system_inventory import POLICIES
from .system_journal import ENTRIES as JOURNAL
from .system_outputs import ENTRIES as OUTPUTS
from .system_outputs import HANDOFFS as OUTPUT_HANDOFFS
from .system_supplements import ENTRIES as SUPPLEMENTS
from .system_supplements import HANDOFFS as SUPPLEMENT_HANDOFFS
from .system_timeline import ENTRIES as TIMELINE
from .system_timeline import HANDOFFS as TIMELINE_HANDOFFS

ENTRIES = (
    EXECUTION | CONTINUATIONS | JOURNAL | OUTPUTS | TIMELINE | CONTROLS | SUPPLEMENTS | CONNECTIONS
)

JOURNAL_ROWS = frozenset({"RoomEvent", "RoomCommandReceipt"})
JOURNAL_TABLES = {"room_events": "RoomEvent", "room_command_receipts": "RoomCommandReceipt"}
FILE_PUBLICATIONS = "app.services.room_file_publications"
FILE_VERSION_READER = f"{FILE_PUBLICATIONS}.published_version"
_SQL_JOURNAL_WRITE = re.compile(
    r"\b(?:insert\s+into|update|delete\s+from|merge\s+into|truncate(?:\s+table)?)\s+"
    r'(?:only\s+)?(?:(?:"\w+"|\w+)\.)?"?(room_events|room_command_receipts)"?\b',
    re.IGNORECASE,
)

# New callers of room proof constructors and durable handoffs require review even
# when they live outside the queue, worker, approval, or Rooms package.
ROOM_HANDOFFS = frozenset(
    {
        "room_context_for_assignment",
        "room_context_for_input",
        "room_context_for_run",
        "room_context_for_approval",
        "room_context_for_question",
        "load_room_work_actor",
        "require_room_work_actor",
        "recheck_room_execution",
        "recheck_room_execution_locked",
        "admit_room_request",
        "require_admitted_room_message",
        "check_deferred_room_message",
        "assignment_message_policy",
        "recover_parked_peer_children",
        "start_parked_peer_child",
        "record_child_reply",
        "admit_peer_question",
        "read_worker_peer_reply",
        "dispatch_room_assignment",
        "deliver_room_input",
        "bind_room_queue_run",
        "observe_room_run",
        "confirmed_work_period",
        "claimed_room_input_source",
        "room_execution_period",
        "admit_room_resume",
        "waiting_room_answer",
        "settle_queued_dispatch_denial",
        "append_event",
        "claim_command",
        "finish_command",
        "lookup_command",
        "append_message_version",
        "read_execution_text",
        "admitted_room_text",
        "check_room_retry_input",
        "check_room_control_input",
        "project_room_statuses",
        "append_wait_event",
        "recover_room_statuses",
        "read_run_instructions",
        "check_instruction_pin",
        "current_instruction_pin",
        "configure_room_text",
        "require_room_text_middleware",
        "require_room_text_workers",
        "require_room_text_capable_workers",
        "lock_room_agent_trees",
    }
)

# Find callers throughout backend/app. Include callbacks passed to a queue/registry,
# imported aliases and the string-based queue facade. Keep common generic names
# such as "claim" local to the named source entries.
HANDOFFS = (
    frozenset(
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
    | ROOM_HANDOFFS
    | CONTROL_HANDOFFS
    | CONNECTION_HANDOFFS
    | SUPPLEMENT_HANDOFFS
    | OUTPUT_HANDOFFS
    | TIMELINE_HANDOFFS
)


def scope_nodes(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """Walk one lexical scope. Nested functions and classes get their own identity."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def source_function(app: Path, owner: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    """Retrieve one reviewed entry from its actual module, including nested callbacks."""
    parts = owner.split(".")
    for end in range(len(parts) - 1, 0, -1):
        path = app.joinpath(*parts[:end]).with_suffix(".py")
        if path.is_file():
            body = ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body
            break
    else:
        raise ValueError(f"Cannot locate the module for {owner}")
    for part in parts[end:]:
        for node in scope_nodes(body):
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name == part
            ):
                body = node.body
                break
        else:
            raise ValueError(f"Cannot locate {part} in {owner}")
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise ValueError(f"{owner} does not name a function")
    return node


def named_calls(body: list[ast.stmt], target: str) -> list[ast.Call]:
    """Find calls spelled as the target or a qualified reference in this scope."""
    return [
        node
        for node in scope_nodes(body)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == target)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == target)
        )
    ]


def _qualified_name(value: ast.expr, aliases: dict[str, str]) -> str:
    if isinstance(value, ast.Name):
        return aliases.get(value.id, value.id)
    if isinstance(value, ast.Attribute):
        return f"{_qualified_name(value.value, aliases)}.{value.attr}"
    return ""


def _journal_write(call: ast.Call, aliases: dict[str, str]) -> str | None:
    op = _qualified_name(call.func, aliases)
    if op.rsplit(".", 1)[-1] in {"insert", "update", "delete"}:
        if call.args:
            op = _qualified_name(call.args[0], aliases)
        elif isinstance(call.func, ast.Attribute):
            op = _qualified_name(call.func.value, aliases)
    module, _, model = op.removesuffix(".__table__").rpartition(".")
    if module in {"app.models.room_journal", "app.models"} and model in JOURNAL_ROWS:
        return "write:" + model
    return None


def module_symbols(tree: ast.Module, module: str) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}

    def visit(body: list[ast.stmt], scope: str, inherited: dict[str, str]) -> None:
        nodes = list(scope_nodes(body))
        aliases = inherited.copy()
        for node in nodes:
            if isinstance(node, ast.ImportFrom):
                origin = node.module or ""
                if node.level:
                    package = f"app.{module}".rpartition(".")[0]
                    origin = resolve_name("." * node.level + origin, package)
                for alias in node.names:
                    target = alias.name
                    if (
                        node.module in {"app.models.room_journal", "app.models"}
                        and target in JOURNAL_ROWS
                    ):
                        target = f"{node.module}.{target}"
                    if node.module == "app.models" and target == "room_journal":
                        target = f"{node.module}.{target}"
                    if f"{origin}.{alias.name}" in (FILE_PUBLICATIONS, FILE_VERSION_READER):
                        target = f"{origin}.{alias.name}"
                    aliases[alias.asname or alias.name] = target
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname and alias.name in {
                        "app.models.room_journal",
                        "app.models",
                        FILE_PUBLICATIONS,
                    }:
                        aliases[alias.asname] = alias.name
        symbols: set[str] = set()
        for node in nodes:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                symbols.add(aliases.get(node.id, node.id).split(".")[-1])
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                symbols.add(node.attr)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                index = {"facade_attr": 0, "getattr": 1}.get(node.func.id)
                if index is not None and index < len(node.args):
                    value = node.args[index]
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        symbols.add(value.value)
            if isinstance(node, ast.Call) and (write := _journal_write(node, aliases)):
                symbols.add(write)
            if (
                isinstance(node, (ast.Name, ast.Attribute))
                and isinstance(node.ctx, ast.Load)
                and _qualified_name(node, aliases) == FILE_VERSION_READER
            ):
                symbols.add(FILE_VERSION_READER)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for table in _SQL_JOURNAL_WRITE.findall(node.value):
                    symbols.add("write:" + JOURNAL_TABLES[table.lower()])
            if isinstance(node, ast.Call) and (
                (
                    isinstance(node.func, ast.Name)
                    and aliases.get(node.func.id, node.func.id) == "RoomExecutionContext"
                )
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "RoomExecutionContext"
                )
            ):
                symbols.add("issue:room_execution_context")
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

    local = (
        {"published_version": FILE_VERSION_READER} if f"app.{module}" == FILE_PUBLICATIONS else {}
    )
    visit(tree.body, module, local)
    return found


def inspect_app(app: Path) -> dict[str, set[str]]:
    modules = set()
    for owner in ENTRIES:
        parts = owner.split(".")
        modules.update(".".join(parts[:end]) for end in range(1, len(parts)))
    result: dict[str, set[str]] = {}
    source_markers = (
        *HANDOFFS,
        *JOURNAL_ROWS,
        "JobType",
        "RoomExecutionContext",
        "published_version",
    )
    for path in sorted(app.rglob("*.py")):
        module = ".".join(path.relative_to(app).with_suffix("").parts)
        source = path.read_text(encoding="utf-8")
        if (
            module in modules
            or any(marker in source for marker in source_markers)
            or _SQL_JOURNAL_WRITE.search(source)
        ):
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
        boundaries = (symbols & HANDOFFS) | {
            name
            for name in symbols
            if name.startswith(("job:", "write:")) or name == FILE_VERSION_READER
        }
        unknown = boundaries.difference(reviewed)
        if unknown:
            errors.append(f"{owner}: unclassified {', '.join(sorted(unknown))}")
    return errors
