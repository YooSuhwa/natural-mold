"""Review of conversation selectors in model tools, including implicit assignment scopes.

Run from the root with `python3 scripts/rooms_contract/entry_tools.py`. Entries describe
the required room behavior. Review any model tool that selects a hidden conversation
through an assignment or captures its server-side execution context.
Remote MCP/registry and linked-workflow payloads are provider data. Their Moldy conversation
binding comes from the server, never from a remote schema property with a similar name.
Assistant write tools bind the dedicated editor session in build_write_tools; their cron
tools also select a destination. Skill Builder operates in a skill-draft session namespace.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import NamedTuple

APP = Path(__file__).resolve().parents[2] / "backend/app"


class Entry(NamedTuple):
    module: str
    tool: str
    selectors: tuple[str, ...] = ()
    model_fields: tuple[str, ...] | None = None


REFERENCE = "conversation_reference/tools.py"
MESSAGES = "conversation_messages/tools.py"
ASYNC_TASKS = "async_tasks/tools.py"
CRON = "agent_runtime/assistant/tools/write_tools/cron.py"
SCHEDULE_READ = "agent_runtime/assistant/tools/read_tools.py"
MEMORY = "agent_runtime/tools/memory.py"
MEMO = "agent_runtime/tools/agent_memo.py"
WORKFLOW = "workflows/chat_tool.py"
QUESTIONS = "agent_runtime/tools/ask_user.py"
SKILLS = "agent_runtime/skill_executor.py"
FILES = "agent_runtime/filesystem_permission_middleware.py"
CHILD = "agent_runtime/prepared_task_middleware.py"
FS_RUNTIME = "agent_runtime/runtime_agent_builder.py"
ROOM_QUESTION = "agent_runtime/tools/room_question.py"
ROOM_NEWS = "agent_runtime/room_news_connection.py"
TOOL_FACTORY = "agent_runtime/tool_factory.py"

# Each reviewed entry has a destination contract. An empty selector tuple means the
# originating run supplies the conversation, or the tool lists within that run's scope.
REVIEW = {
    "Exclude room origins and targets from personal history and delegation": {
        Entry(REFERENCE, "search_conversations"),
        Entry(REFERENCE, "read_conversation", ("conversation_id",)),
        Entry(REFERENCE, "list_artifacts", ("conversation_id",)),
        Entry(REFERENCE, "read_artifact", ("artifact_id",)),
        Entry(MESSAGES, "send_to_conversation", ("conversation_id",)),
        Entry(ASYNC_TASKS, "start_async_task"),
        Entry(ASYNC_TASKS, "check_async_task", ("task_id",)),
        Entry(ASYNC_TASKS, "update_async_task", ("task_id",)),
        Entry(ASYNC_TASKS, "cancel_async_task", ("task_id",)),
        Entry(ASYNC_TASKS, "list_async_tasks"),
    },
    "Reject a selected room conversation in the schedule service": {
        Entry(CRON, "create_cron_schedule", ("target_conversation_id",)),
    },
    "Hide schedules bound to a room on private writes by ID or name, and reject room targets": {
        Entry(
            CRON, "update_cron_schedule", ("schedule_id", "schedule_name", "target_conversation_id")
        ),
        Entry(CRON, "delete_cron_schedule", ("schedule_id", "schedule_name")),
        Entry(CRON, "enable_cron_schedule", ("schedule_id", "schedule_name")),
        Entry(CRON, "disable_cron_schedule", ("schedule_id", "schedule_name")),
    },
    "Keep internal conversation IDs out of serialized schedule results": {
        Entry(SCHEDULE_READ, "list_cron_schedules"),
        Entry(SCHEDULE_READ, "get_cron_schedule", ("schedule_id",)),
    },
    "Disable in room runs, including approval resumes": {
        Entry(MEMORY, "propose_memory"),
        Entry(MEMORY, "save_user_memory"),
        Entry(MEMORY, "save_agent_memory"),
        Entry(MEMORY, "search_memory"),
        Entry(MEMO, "propose_agent_memo"),
        Entry(WORKFLOW, "workflow_*"),
    },
    "Require the current assignment and requester for protected question and answer": {
        Entry(QUESTIONS, "ask_user"),
        Entry(ROOM_QUESTION, "ask_user", model_fields=("options", "question")),
        Entry(
            ROOM_QUESTION,
            "ask_user",
            model_fields=("max_selections", "min_selections", "mode", "options", "question"),
        ),
    },
    "Use only the resource and requester connection selected for the current Room run": {
        Entry(ROOM_NEWS, "naver_search_news", model_fields=("query",)),
        Entry(TOOL_FACTORY, "current_datetime", model_fields=()),
    },
    "Keep off the initial text path; require assignment, file guards and checked output": {
        Entry(SKILLS, "execute_in_skill", ("skill_directory",)),
        Entry(FILES, "ls", ("path",)),
        Entry(FILES, "read_file", ("file_path",)),
        Entry(FILES, "write_file", ("file_path",)),
        Entry(FILES, "edit_file", ("file_path",)),
        Entry(FILES, "glob", ("path",)),
        Entry(FILES, "grep", ("path",)),
    },
    "Keep off the initial text path; require parent and child authority and budget": {
        Entry(CHILD, "task", ("subagent_type",)),
    },
    "Deny generic execution in the scoped filesystem": {Entry(FS_RUNTIME, "execute")},
    "Keep the dedicated skill-draft sandbox namespace separate from conversations": {
        Entry("agent_runtime/skill_builder/tools.py", "test_skill_draft"),
    },
}

# Every registration in these families can implicitly use the server's current run.
SCOPED_FAMILIES = {REFERENCE, MESSAGES, ASYNC_TASKS, MEMORY, MEMO, WORKFLOW, QUESTIONS, SKILLS}
IDENTIFIER = re.compile(
    r"(?:conversation|thread|artifact|task|roomassignment|roomexecutionbinding)ids?$", re.IGNORECASE
)
CONVERSATION_KEY = re.compile(
    r"(?:conversation|thread|roomassignment|roomexecutionbinding)id$", re.IGNORECASE
)
ROOM_EXECUTION = {
    "room_execution",
    "RoomExecutionContext",
    "RoomExecutionBinding",
    "RoomAssignment",
    "RoomAssignmentRun",
    "RoomDelivery",
}
Function = (ast.FunctionDef, ast.AsyncFunctionDef)


def _symbol(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _injected(annotation: ast.expr | None, aliases: dict[str, str]) -> bool:
    if not isinstance(annotation, ast.Subscript) or not isinstance(annotation.slice, ast.Tuple):
        return False
    symbol = _symbol(annotation.value)
    return aliases.get(symbol, symbol) == "Annotated" and any(
        aliases.get(_symbol(marker), _symbol(marker)) == "InjectedToolCallId"
        for marker in annotation.slice.elts[1:]
    )


def _model_fields(
    model: ast.ClassDef,
    schemas: dict[str, ast.ClassDef],
    aliases: dict[str, str],
    seen: frozenset[str] = frozenset(),
) -> set[str]:
    if model.name in seen:
        return set()
    lineage = seen | {model.name}
    result: set[str] = set()
    for base in model.bases:
        if parent := schemas.get(_symbol(base)):
            result.update(_model_fields(parent, schemas, aliases, lineage))
    for field in model.body:
        if not isinstance(field, ast.AnnAssign):
            continue
        if not seen and _injected(field.annotation, aliases):
            continue
        names = {_symbol(field.target)}
        metadata = [field.value, *ast.walk(field.annotation)]
        for value in metadata:
            if isinstance(value, ast.Call):
                for kw in value.keywords:
                    if kw.arg in {"alias", "validation_alias", "serialization_alias"}:
                        names.update(
                            n.value
                            for n in ast.walk(kw.value)
                            if isinstance(n, ast.Constant) and isinstance(n.value, str)
                        )
        result.update(names)
        for annotation in ast.walk(field.annotation):
            if child := schemas.get(_symbol(annotation)):
                result.update(
                    f"{name}.{sub}"
                    for name in names
                    for sub in _model_fields(child, schemas, aliases, lineage)
                )
    return result


def _runtime_keys(fn: ast.FunctionDef | ast.AsyncFunctionDef, aliases: dict[str, str]) -> set[str]:
    """Includes selectors supplied by server-side run state instead of tool arguments."""
    keys = set()
    for node in ast.walk(fn):
        key = _symbol(node)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            key = str(node.slice.value)
        if (
            isinstance(node, ast.Call)
            and _symbol(node.func) == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            key = str(node.args[0].value)
        if (
            isinstance(node, ast.Call)
            and _symbol(node.func) == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
        ):
            key = str(node.args[1].value)
        if key:
            keys.add(aliases.get(key, key))
    return keys


def scan_module(module: str, source: str) -> set[Entry]:
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    aliases = {
        alias.asname: alias.name
        for n in nodes
        if isinstance(n, ast.ImportFrom)
        for alias in n.names
        if alias.asname
    }
    functions = {n.name: n for n in nodes if isinstance(n, Function)}
    constants: dict[str, str] = {}
    schemas = {n.name: n for n in nodes if isinstance(n, ast.ClassDef)}
    tool_classes = {
        name
        for name, model in schemas.items()
        if any(
            aliases.get(_symbol(base), _symbol(base)) == "StructuredTool" for base in model.bases
        )
    }
    # A shared builtin factory also constructs the Room-specific clock. The
    # registration belongs to the native entry only while this specialization exists.
    native_factories = {
        _symbol(call.func)
        for call in nodes
        if isinstance(call, ast.Call)
        and any(
            aliases.get(_symbol(arg), _symbol(arg)) == "RoomClockTool"
            for arg in [*call.args, *(kw.value for kw in call.keywords)]
        )
    }
    native_registrations = {
        child
        for name in native_factories
        if (builder := functions.get(name)) is not None
        for child in ast.walk(builder)
        if isinstance(child, ast.Call)
    }
    class_constructors = {
        child
        for name in tool_classes
        for child in ast.walk(schemas[name])
        if isinstance(child, ast.Call) and _symbol(child.func) == "cls"
    }
    found: set[Entry] = set()
    for item in tree.body:
        if not isinstance(item, (ast.Assign, ast.AnnAssign)) or item.value is None:
            continue
        target = item.targets[0] if isinstance(item, ast.Assign) else item.target
        key = _symbol(target)
        if isinstance(item.value, ast.Constant) and isinstance(item.value.value, str):
            constants[key] = item.value.value
        if module == FILES and key == "_PATH_ARGUMENTS":
            found.update(
                Entry(module, tool, (field,))
                for tool, field in ast.literal_eval(item.value).items()
            )
        if (
            module == FS_RUNTIME
            and key == "_MOLDY_FILESYSTEM_TOOL_NAMES"
            and "execute" in ast.literal_eval(item.value)
        ):
            found.add(Entry(module, "execute"))

    if module == CHILD and "TASK_TOOL_NAME" in constants:
        # The installed TaskToolSchema defines the task selector read by the dispatcher.
        for n in nodes:
            if (
                isinstance(n, ast.Attribute)
                and _symbol(n.value) == "args"
                and n.attr == "subagent_type"
            ):
                found.add(Entry(module, constants["TASK_TOOL_NAME"], (n.attr,)))

    def record(
        callback: str, name: ast.expr | None, schema: ast.expr | None, *, native: bool = False
    ) -> None:
        fn = functions.get(callback)
        if fn is None:
            return  # An adapter forwards to a callback supplied by its registration site.
        tool = callback
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            tool = name.value
        elif isinstance(name, ast.Call):
            tool = (
                constants.get("TOOL_PREFIX", "") + "*"
                if module == WORKFLOW and _symbol(name.func) == "tool_name"
                else ast.unparse(name)
            )
        elif name is not None:
            tool = constants.get(_symbol(name), callback)
        model = schemas.get(_symbol(schema))
        if model is None:
            fields = {
                arg.arg
                for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)
                if not _injected(arg.annotation, aliases)
            }
        else:
            fields = _model_fields(model, schemas, aliases)
        keys = _runtime_keys(fn, aliases)
        room_execution = bool(keys & ROOM_EXECUTION)
        ids = {field for field in fields if IDENTIFIER.search(field.replace("_", ""))}
        if room_execution:
            # Only a room execution binding can turn these unqualified IDs into a hidden
            # conversation. Ordinary room metadata and MCP binding IDs are separate.
            ids.update(
                field
                for field in fields
                if field.rsplit(".", 1)[-1].replace("_", "").lower()
                in {"assignmentid", "bindingid"}
            )
        if module == SKILLS:
            ids.update(field for field in fields if field == "skill_directory")
        read_schedule = module == SCHEDULE_READ and tool in {
            "get_cron_schedule",
            "list_cron_schedules",
        }
        if read_schedule or module == CRON:
            ids.update(fields & {"schedule_id", "schedule_name"})
        captured = room_execution or any(
            CONVERSATION_KEY.search(key.replace("_", "")) for key in keys
        )
        native = native or module in {ROOM_NEWS, ROOM_QUESTION}
        if ids or read_schedule or module in SCOPED_FAMILIES or captured or native:
            found.add(
                Entry(module, tool, tuple(sorted(ids)), tuple(sorted(fields)) if native else None)
            )

    for n in nodes:
        if isinstance(n, Function):
            for dec in n.decorator_list:
                call = dec if isinstance(dec, ast.Call) else None
                decorator = _symbol(call.func if call else dec)
                if aliases.get(decorator, decorator) == "tool":
                    opts = {kw.arg: kw.value for kw in call.keywords} if call else {}
                    record(
                        n.name,
                        call.args[0] if call and call.args else None,
                        opts.get("args_schema"),
                    )
        if not isinstance(n, ast.Call):
            continue
        symbol = _symbol(n.func)
        factory = aliases.get(symbol, symbol)
        if factory in {"from_function", "StructuredTool", *tool_classes} or n in class_constructors:
            opts = {kw.arg: kw.value for kw in n.keywords}
            fn = opts.get("coroutine") or opts.get("func") or (n.args[0] if n.args else None)
            record(
                _symbol(fn),
                opts.get("name"),
                opts.get("args_schema"),
                native=n in native_registrations,
            )
        elif factory == "tool" and len(n.args) >= 3:
            # The C1 and A3 factories wrap from_function(name, callback, model, ...).
            name, fn, schema = n.args[:3]
            record(_symbol(fn), name, schema)
    return found


def discover(root: Path = APP) -> set[Entry]:
    result: set[Entry] = set()
    for path in root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if not any(
            token in source
            for token in (
                "from_function",
                "StructuredTool",
                "@tool",
                ".tool",
                "TASK_TOOL_NAME",
                "_MOLDY_FILESYSTEM_TOOL_NAMES",
            )
        ):
            continue
        result.update(scan_module(path.relative_to(root).as_posix(), source))
    return result


def check(actual: set[Entry]) -> list[str]:
    expected = set().union(*REVIEW.values())
    return [
        *(f"unreviewed: {e}" for e in sorted(actual - expected)),
        *(f"missing or changed: {e}" for e in sorted(expected - actual)),
    ]


if __name__ == "__main__":
    entries = discover()
    issues = check(entries)
    if issues:
        sys.exit("\n".join(issues))
    print(f"{len(entries)} conversation-related tool entries match their room contracts")
