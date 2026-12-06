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
ROOM_JOB_TYPES = {
    "ROOM_RUN_JOB",
    "LEGACY_GATED_ROOM_RUN_JOB",
    "GATED_ROOM_RUN_JOB",
    "ROOM_TEXT_RUN_JOB",
    "LEGACY_ROOM_TEXT_CONTROL_JOB",
    "ROOM_TEXT_CONTROL_JOB",
    "ROOM_JOBS",
}
PROVENANCE_NAMES = ROOM_JOB_TYPES | {
    "ROOM_CONTROL_METADATA_KEY",
    "ROOM_CONTROL_VERSION",
    "LEGACY_ROOM_CONTROL_VERSION",
    "SUPPORTED_ROOM_CONTROL_VERSIONS",
    "run_source",
    "run_path",
    "conversation_source",
    "origin_run_path",
    "_HUMAN_STARTED",
    "RUN_SOURCES",
    "_RUN_SOURCES",
    "CHAT_JOBS",
}
ROOM_CONTEXT_MARKERS = {
    "RoomExecutionContext",
    "RoomRunAdmission",
    "room_admission",
    "room_context",
    "room_controls_enabled",
    "extended_room_controls",
    "room_execution",
    "room_text_only",
    "room_work",
    "_room_receipts",
}
ROOM_AUTHORITY_CALLS = {
    "RoomExecutionContext",
    "RoomRunAdmission",
    "bind_run_clock",
    "bind_configured_room_news",
    "configure_room_news",
    "claimed_room_input_source",
    "checked_room_question_call",
    "checked_room_news_call",
    "confirmed_work_period",
    "issue_room_run_admission",
    "load_execution_conversation",
    "load_execution_rows",
    "load_room_answer",
    "load_room_resume",
    "load_room_run_progress_source",
    "load_room_work_actor",
    "load_run_control_version",
    "recheck_room_execution",
    "recheck_room_execution_locked",
    "recheck_resource_connections",
    "recheck_locked_clock",
    "recheck_locked_news",
    "references_room_execution",
    "require_room_work_actor",
    "require_room_control_capable_workers",
    "require_room_news_selection",
    "require_room_news_dispatch_approval",
    "require_run_news_connection",
    "require_room_run_admission",
    "require_room_revocations_clear",
    "require_room_writable",
    "room_approval_decision_audited",
    "room_context_for_approval",
    "room_context_for_assignment",
    "room_context_for_input",
    "room_context_for_question",
    "room_context_for_run",
    "room_clock_configs",
    "room_execution_preflight_current",
    "room_question_runtime_enabled",
    "settle_room_clock",
    "settle_room_news",
    "selected_room_news",
    "supports_room_controls",
    "verified_control_version",
}
ROOM_AUTHORITY_MODULES = {
    "authz/room_execution_actor.py",
    "authz/room_execution_provenance.py",
    "authz/room_execution_scope.py",
    "authz/room_execution_wait.py",
    "authz/room_work_audience.py",
    "authz/room_work_provenance_scope.py",
}
ROOM_AUTHORITY_FUNCTIONS = {
    ("agent_runtime/room_clock_approval.py", "bind_run_clock"),
    ("agent_runtime/room_clock_approval.py", "is_clock_resource"),
    ("agent_runtime/room_clock_approval.py", "is_room_clock_config"),
    ("agent_runtime/room_clock_approval.py", "room_clock_configs"),
    ("agent_runtime/room_clock_approval.py", "recheck_locked_clock"),
    ("agent_runtime/room_clock_approval.py", "settle_room_clock"),
    ("agent_runtime/room_news_access.py", "_candidate"),
    ("agent_runtime/room_news_access.py", "_locked_resource"),
    ("agent_runtime/room_news_access.py", "_personal_context"),
    ("agent_runtime/room_news_access.py", "_plan_tools"),
    ("agent_runtime/room_news_access.py", "require_room_news_selection"),
    ("agent_runtime/room_news_access.py", "room_news_headers"),
    ("agent_runtime/room_news_connection.py", "configure_room_news"),
    ("agent_runtime/room_news_connection.py", "is_room_news_config"),
    ("agent_runtime/room_news_connection.py", "is_room_news_tool"),
    ("agent_runtime/room_news_connection.py", "_news_count"),
    ("agent_runtime/room_news_connection.py", "require_news_receipt_access"),
    ("agent_runtime/room_news_connection.py", "require_run_news_connection"),
    ("approvals/room_product_tool_resume.py", "_require_registered_clock"),
    ("approvals/room_news_dispatch.py", "check_news_approval_pin"),
    ("approvals/room_news_dispatch.py", "require_room_news_dispatch_approval"),
    ("approvals/room_visibility.py", "_pending_clock_visible"),
    ("conversation_gate/room_message_source.py", "read_execution_text"),
    ("conversation_gate/room_message_source.py", "verify_room_message_version"),
    ("conversation_gate/room_news_approval.py", "settle_room_news"),
    ("conversation_gate/room_news_approval.py", "news_approval_checkpoint_enabled"),
    ("conversation_gate/room_model_supplements.py", "lock_room_dispatch_owner"),
    ("conversation_gate/room_supplements.py", "read_room_supplement"),
    ("conversation_gate/room_supplements.py", "verify_room_supplement"),
    ("conversation_runs/room_controls.py", "verified_control_version"),
    ("guardrails/pinning.py", "_latest_pinned"),
    ("services/audit_org_scope.py", "references_room_execution"),
    ("services/room_file_access.py", "inspect_stored_file"),
    ("services/room_file_attribution.py", "_origins"),
    ("services/room_file_attribution.py", "published_file_views"),
    ("services/room_file_names.py", "rename_file"),
    ("services/room_file_candidates.py", "private_candidate"),
    ("services/room_file_publications.py", "_published"),
    ("services/room_file_publications.py", "_visible_versions"),
    ("services/room_file_publications.py", "_store_publication.validate"),
    ("services/room_file_publications.py", "publish_candidate"),
    ("services/room_journal.py", "_lookup"),
    ("services/room_journal.py", "_scope"),
    ("services/room_journal.py", "append_event"),
    ("services/room_journal.py", "journal_page"),
    ("services/room_message_versions.py", "append_message_version"),
    ("services/room_message_versions.py", "assignment_input_version"),
    ("services/room_progress_projection.py", "read_approved_room_progress"),
    ("services/room_progress_dispatcher.py", "_candidates"),
    ("services/room_progress_recovery.py", "_owner_is_running"),
    ("services/room_progress_recovery.py", "recover_room_progress"),
    ("services/room_run_progress_source.py", "_released_prefix"),
    ("services/room_run_progress_source.py", "load_room_run_progress_source"),
    ("services/room_run_news_selection.py", "bind_configured_room_news"),
    ("services/room_timeline_assignments.py", "_recipient"),
    ("services/room_timeline_messages.py", "_current"),
    ("services/room_timeline_messages.py", "_verified_tombstone"),
    ("services/room_timeline_messages.py", "project_message"),
    ("services/room_timeline_projection.py", "_bundle"),
    ("services/room_timeline_projection.py", "_scope_events"),
    ("services/room_timeline_scope.py", "RoomTimelineScope.require_actor"),
    ("services/room_timeline_scope.py", "timeline_scope"),
    ("services/room_timeline_stream_db.py", "journal_keys"),
    ("services/room_timeline_stream_db.py", "journal_watermarks"),
    ("services/room_timeline_transport.py", "_candidates"),
    ("services/room_work_resume.py", "_resume_pair"),
}
ROOM_LINK_CALLS = {
    "ExecutionEntry",
    "RoomAudienceGrant",
    "_current",
    "_public_post",
    "_require_run_detail",
    "_require_wait",
    "access_file_room",
    "authorize_assignment_detail",
    "authorize_room",
    "batch_check",
    "check_resumed_room_intent",
    "check_room_call_budget",
    "check_room_question_wait",
    "checked_message_text",
    "checked_object_bytes",
    "compare_digest",
    "confirmed_periods",
    "effective_room_role",
    "inspect_room_file",
    "inspect_text",
    "live_room_agent_predicate",
    "lock_journal_writer",
    "private_candidate",
    "private_run_predicate",
    "private_scope_predicate",
    "product_wait_policy",
    "read_room_publication_policy",
    "recheck_room_policy",
    "require_actor",
    "require_checked_file",
    "require_room_work_audience",
    "retained_file_policy",
    "room_checkpoint_interrupts",
    "room_execution_period",
    "room_permissions",
    "verify_product_tool_slot",
    "verify_room_message_version",
    "verify_room_supplement",
    "verify_room_text_digest",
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
    "is_distinct_from",
    "is_not_distinct_from",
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
    values = {n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)}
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
    if names & (CONVERSATION_SOURCES | PROVENANCE_NAMES | aliases) or "CHAT" in names | values:
        return True
    if (
        "ui" in values
        or ("room" in values and "source" in names)
        or ("room_text" in values and "surface" in names)
    ):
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


def authority_sql_slot(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str | None:
    # A predicate projected as a SELECT column does not filter the bound rows.
    while parent := parents.get(node):
        if isinstance(parent, ast.Call) and node in parent.args:
            slot = name(parent.func)
            if slot in {
                "select",
                "join",
                "join_from",
                "outerjoin",
                "where",
                "filter",
                "having",
            }:
                return slot
        node = parent
    return None


def source_collection(node: ast.AST | None) -> bool:
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return False
    names, values = selectors(node)
    return bool(names & (CONVERSATION_SOURCES | ROOM_JOB_TYPES) or values & {"ui", "CHAT"})


def discover_file(file: str, source: str, switches: dict | None = None) -> list[Site]:
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    aliases: set[str] = set()
    imported_calls = ROOM_AUTHORITY_CALLS.copy()
    imported_markers = ROOM_CONTEXT_MARKERS.copy()
    local_markers: dict[ast.AST, set[str]] = {}
    local_calls: dict[ast.AST, set[str]] = {}

    def owner(node: ast.AST) -> ast.AST:
        while node in parents and not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            node = parents[node]
        return node

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(
                a.asname
                for a in node.names
                if a.asname and a.name in CONVERSATION_SOURCES | PROVENANCE_NAMES
            )
            imported_calls.update(
                a.asname for a in node.names if a.asname and a.name in ROOM_AUTHORITY_CALLS
            )
            imported_markers.update(
                a.asname for a in node.names if a.asname and a.name in ROOM_CONTEXT_MARKERS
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
    # A local variable named "room" can stand for a verified execution context
    # in one function and an ordinary Room row in another.
    assignable_markers = any(marker in source for marker in ROOM_CONTEXT_MARKERS)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            target_nodes = node.targets if isinstance(node, ast.Assign) else [node.target]
            targets = {target.id for target in target_nodes if isinstance(target, ast.Name)}
            if assignable_markers and (
                name(node.value) in imported_markers
                or (
                    (
                        isinstance(node.value, (ast.Compare, ast.BoolOp, ast.UnaryOp))
                        or isinstance(node.value, ast.Call)
                        and name(node.value.func) in {"isinstance", "getattr", "bool"}
                    )
                    and selectors(node.value)[0] & imported_markers
                )
            ):
                local_markers.setdefault(owner(node), set()).update(targets)
            if name(node.value) in imported_calls:
                local_calls.setdefault(owner(node), set()).update(targets)

    sites: dict[ast.AST, Site] = {}
    switches = switches or {}

    def visit(
        node: ast.AST,
        scope: tuple[str, ...],
        room_markers: set[str],
        authority_calls: set[str],
    ) -> None:
        qualified = ".".join(scope) or "<module>"
        authority_scope = (
            file in ROOM_AUTHORITY_MODULES or (file, qualified) in ROOM_AUTHORITY_FUNCTIONS
        )
        selected = None
        override = None
        expected = None
        if node in local_markers:
            room_markers = room_markers | local_markers[node]
        if node in local_calls:
            authority_calls = authority_calls | local_calls[node]
        origin_aliases = aliases | room_markers | authority_calls
        if (
            isinstance(node, ast.Subscript)
            and name(node.value) == "Literal"
            and selectors(node)[1] & {"ui", "CHAT"}
        ):
            selected = node
        elif isinstance(node, ast.Compare) and (
            authority_scope or concerns_origin(node, file, origin_aliases)
        ):
            selected = contextual_predicate(node, parents)
        elif (
            isinstance(node, ast.GeneratorExp)
            and authority_scope
            and authority_sql_slot(node, parents)
        ):
            selected = node
        elif isinstance(node, (ast.If, ast.IfExp, ast.While, ast.Assert)):
            # A helper may decide the path without an inline equality (e.g.
            # `not protects_storage_path(cfg.run_path)`).
            if isinstance(node, ast.IfExp) and (
                selectors(node.test)[0] & room_markers or selectors(node)[0] & ROOM_JOB_TYPES
            ):
                selected = node
            elif authority_scope or concerns_origin(node.test, file, origin_aliases):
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
        elif isinstance(node, ast.Call) and (
            name(node.func) in authority_calls
            or authority_scope
            and name(node.func) in ROOM_LINK_CALLS
            or any(isinstance(arg, ast.Constant) and arg.value == "CHAT" for arg in node.args)
        ):
            selected = node
        elif isinstance(node, (ast.For, ast.comprehension)) and name(node.iter) in (
            ROOM_JOB_TYPES | {"CHAT_JOBS"}
        ):
            selected = node.iter
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "require" and name(node.func.value) == "AgentRunSource":
                selected = node
            elif node.func.attr in SQL_PREDICATES and (
                authority_scope or concerns_origin(node, file, origin_aliases)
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
                node.value is not None
                and isinstance(node.value, (ast.Compare, ast.BoolOp, ast.UnaryOp))
                and name(target) in room_markers
            ):
                selected = node.value
            elif (
                name(target) in CONVERSATION_SOURCES
                or authority_scope
                and name(target) == "required"
                or name(target) in ROOM_JOB_TYPES
                or node.value is not None
                and name(node.value) in ROOM_JOB_TYPES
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
        elif isinstance(node, ast.keyword) and (
            node.arg in {"room_context", "room_execution", "execution_conversation_id"}
            or node.arg == "room_work"
            and selectors(node.value)[0] & room_markers
            or name(node.value) in room_markers
            or name(node.value) in ROOM_JOB_TYPES
            or isinstance(node.value, ast.UnaryOp)
            and name(node.value.operand) in room_markers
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
            or node.value is not None
            and name(node.value) in ROOM_JOB_TYPES
            or isinstance(node.value, ast.Constant)
            and node.value.value in PATH_VALUES | {"CHAT"}
            and (file in SOURCE_MODULES or "source" in qualified or "path" in qualified)
        ):
            selected = node
        elif isinstance(node, ast.match_case) and isinstance(
            match_owner := parents.get(node), ast.Match
        ):
            subject = match_owner.subject
            if concerns_origin(subject, file, origin_aliases) or concerns_origin(
                node.pattern, file, origin_aliases
            ):
                selected = node.pattern
                override = f"match {ast.unparse(subject)} case {ast.unparse(node.pattern)}"
        elif (
            isinstance(node, ast.Subscript)
            and file in SOURCE_MODULES
            and name(node.value) in MAPPING_NAMES
        ):
            selected = node
        if (file, qualified) in switches and isinstance(node, (ast.expr, ast.stmt, ast.keyword)):
            spelling = ast.unparse(node)
            if spelling in switches[file, qualified]:
                selected, override, expected = (
                    node.value if isinstance(node, ast.Expr) else node,
                    spelling,
                    switches[file, qualified][spelling],
                )
        if selected is not None and (selected not in sites or expected):
            expression = override or ast.unparse(selected)
            if authority_scope and not expected:
                slot = authority_sql_slot(selected, parents)
                if slot:
                    expression = f"{slot}: {expression}"
            sites[selected] = Site(file, qualified, expression, selected, expected)
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                positional = node.args.posonlyargs + node.args.args
                defaults = list(
                    zip(
                        positional[len(positional) - len(node.args.defaults) :],
                        node.args.defaults,
                        strict=True,
                    )
                )
                defaults += list(zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True))
                for arg, default in defaults:
                    if arg.arg not in {"run_source", "run_path", "source"} or default is None:
                        continue
                    if selectors(default)[1] & (CONVERSATION_VALUES | PATH_VALUES | {"CHAT"}):
                        sites[default] = Site(
                            file,
                            ".".join(scope),
                            f"{arg.arg}={ast.unparse(default)}",
                            default,
                        )
        for child in ast.iter_child_nodes(node):
            visit(child, scope, room_markers, authority_calls)

    visit(tree, (), imported_markers, imported_calls)
    return sorted(sites.values(), key=lambda site: site.key)


def discover(root: Path, switches: dict | None = None) -> list[Site]:
    if switches is None:
        switches = SWITCHES
    app = root / "backend/app"
    # These terms cover every grammar rule above. Most application modules have
    # neither a conversation selector nor a run origin, so avoid parsing those.
    relevant = re.compile(
        r"source|run_path|['\"](?:ui|chat)['\"]|room|CHAT_JOBS|load_execution_conversation"
        r"|execution_conversation_id",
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
        (s.file, s.scope, s.expression, s.switch_expectation) for s in sites if s.switch_expectation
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
        f"Reviewed {len(sites)} Python sites in {len({s.file for s in sites})} files "
        f"and {len(frontend)} frontend entries."
    )


if __name__ == "__main__":
    main()
