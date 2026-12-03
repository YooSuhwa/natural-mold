"""Gateway consumer contracts for private chat and room assignment execution.

The existing test_conversation_gate_boundary registry owns compatibility proof
issuers and first writers. Here we register the remaining points at which a
caller decides a channel, accepts a proof, restores a policy, or binds a reader.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

# Standard ui/draft sends, continuations, and pinned retries keep their private
# web policy. A room has a separate first-write owner and recipient projection.
EXPECTED: dict[str, set[str]] = {
    # The private web adapter checks its own path. Room lookup returns room_ingress for every
    # profile.
    "web_input_path": {
        "conversation_gate/metadata:VisibleTitles.for_list",
        "guardrails/pinning:queue_admission_policy",
        "services/ag_ui_read_target:resolve_web_read_policy",
        "services/ag_ui_start:accept_start",
        "services/ag_ui_web_gate:prepare_web_intake",
        "services/ag_ui_web_gate:recheck_web_intake",
        "services/conversation_continuation_gate:_require_unprotected_web_policy",
        "services/conversation_run_queue_persistence:enqueue_input_with_result",
    },
    # The private inbox, preview and encrypted delivery each require their own purpose.
    "GateScope": {
        "conversation_runs/inbox:inbox_gate_value",
        "security/ag_ui_delivery_envelope:_scope",
        "services/ag_ui_web_gate:prepare_web_intake",
        "services/agent_execution_acceptance:_preview_value",
    },
    # Company settings and preview publish web coverage only. Room availability needs its own
    # activation.
    "product_path_integrated": {
        "conversation_gate/ingress:_compatibility_available",
        "conversation_gate/policy:GatePolicy.path_status",
        "services/conversation_gate_admin:update",
        "services/conversation_gate_preview:preview",
        "services/conversation_run_queue_persistence:enqueue_input_with_result",
    },
    "path_status": {
        "services/conversation_gate_admin:_view",
        "services/conversation_gate_preview:_result",
    },
    # The inbox, envelope and preview check scope and body. Queue pins verify authenticity.
    "require_admitted": {
        "conversation_runs/inbox:post_to_inbox",
        "security/ag_ui_delivery_envelope:seal_delivery",
        "services/agent_execution_acceptance:accept_owned_execution",
    },
    "validate_proof": {
        "conversation_gate/ingress:require_admitted",
        "guardrails/pinning:pin_admission_guardrails",
    },
    # The private web first writer rechecks publication under lock. Rooms needs its own writer.
    "recheck_web_versions": {
        "services/conversation_run_queue_persistence:enqueue_input_with_result",
    },
    # Private worker capability, input pin restoration and takeover do not establish room
    # membership.
    "require_gate_capable_workers": {
        "services/ag_ui_web_gate:check_new_web_post",
        "services/conversation_gate_admin:_view",
        "services/conversation_gate_admin:update",
        "services/conversation_gate_preview:preview",
    },
    "queue_admission_policy": {
        "services/conversation_run_queue_claim:claim_next_input",
        "services/conversation_run_queue_launch:_launch_claimed_input",
        "services/conversation_run_queue_mutations:require_unprotected_input",
        "services/conversation_run_queue_promotion:promote_pending_input",
        # A recovered room run must restore its own claimed input's current policy.
        "services/conversation_run_recovery:_require_room_recovery_admission",
    },
    "restore_admission_policy": {
        "conversation_runs/jobs:_bound_job_type",
        "guardrails/pinning:admission_policy_for_input",
    },
    "guardrails_for_takeover": {
        "services/conversation_run_recovery:_recover",
    },
    # A private execution pin gates native storage. Each room recipient requires new checks.
    "execution_output_policy": {
        "agent_runtime/langgraph_stream_execution:_stream_langgraph_body",
    },
    "NativeOutputGate": {
        "agent_runtime/langgraph_event_delivery:ProtocolEventDelivery.__init__",
    },
    # Private snapshot and live projection resolve the current viewer. Room readers require
    # separate grants.
    "resolve_web_read_policy": {
        "services/ag_ui_read_target:conversation_output_policy",
        "services/ag_ui_read_target:resolve_read_target",
        "services/ag_ui_snapshot_targets:load_completed_root_targets",
    },
    "current_web_output_policy": {
        "conversation_gate/metadata:VisibleTitles.for_list",
        "services/ag_ui_read:_Reader.check_delivery",
        "services/ag_ui_read_target:resolve_web_read_policy",
    },
    # Private live and snapshot cursors bind identical disclosure grants. A room cursor needs
    # its reader.
    "cursor_scope_for": {
        "services/ag_ui_read_target:resolve_read_target",
        "services/ag_ui_snapshot_targets:load_completed_root_targets",
    },
    "RecipientPublication": {
        "services/ag_ui_read_projection:CommittedProjection.__init__",
    },
    # The synthetic stage revalidates a fixture message persisted by the harness.
    # A production first writer must establish room ingress before accepting user content.
    "RoomMessage": set(),
    "room_message_digest": {"conversation_gate/room_delivery:_message_policy"},
    # A subsequent command can re-admit a fixture after an unrelated tenant settings change
    # only while every protection rule and the detector revision remain unchanged.
    "room_policy_semantic_digest": {"conversation_gate/room_delivery:_message_policy"},
    "_message_policy": {
        "conversation_gate/room_delivery:assignment_message_policy",
        "conversation_gate/room_delivery:check_deferred_room_message",
        "conversation_gate/room_delivery:require_admitted_room_message",
    },
    "assignment_message_policy": {
        "conversation_gate/room_delivery:_delivery_value",
        "services/room_work_dispatch_denial:settle_queued_dispatch_denial",
    },
    "check_deferred_room_message": {"services/room_work_commands:advance_room_work_command"},
    "require_admitted_room_message": {"services/room_work:admit_room_request"},
    # The assignment inbox carries only IDs. Both first admission and recovery
    # derive their payload and policy from the request and its exact recipient.
    "RoomAssignmentInput": {"services/room_assignment_inbox:deliver_room_input"},
    "record_room_input": {"conversation_runs/inbox:post_to_inbox"},
    "verify_room_input": {
        "guardrails/pinning:queue_admission_policy",
        "services/room_run_admission:issue_room_run_admission",
    },
    "admit_room_input_execution": {"services/conversation_run_queue_claim:claim_next_input"},
    # A resume carries one sealed, finite answer to the same physical interrupt.
    "RoomResumeInput": {"services/room_work_resume:admit_room_resume"},
    "record_room_resume_input": {"conversation_runs/inbox:post_to_inbox"},
    "verify_room_resume_input": {
        "conversation_runs/commands:load_command",
        "guardrails/pinning:queue_admission_policy",
    },
    "admit_room_resume_execution": {"services/room_work_resume:admit_room_resume"},
    "prepare_room_resume_answer": {"conversation_runs/commands:_respond_input"},
    "load_room_resume": {
        "services/room_run_admission:_decided_interrupt",
        "services/room_work_resume:waiting_room_answer",
    },
    "load_room_answer": {
        "services/room_run_admission:_decided_interrupt",
        "services/room_work_resume:waiting_room_answer",
    },
    "waiting_room_answer": {
        "services/room_work_resume:admit_room_resume",
        "services/room_work_dispatch_denial:settle_queued_dispatch_denial",
    },
    # The transaction's room lock must be accompanied by this exact input or wait capability.
    "RoomRunAdmission": {"services/room_run_admission:issue_room_run_admission"},
    "issue_room_run_admission": {"services/agent_execution_acceptance:_admit_room_execution"},
    "_accept_execution": {
        "services/agent_execution_acceptance:_admit_room_execution",
        "services/agent_execution_acceptance:accept_owned_execution",
    },
    "require_room_run_admission": {
        "services/conversation_run_creation:create_run_from_locked_proof"
    },
    # These opens return private commands or requester-only control decisions.
    # Room approval and connection answers bind their own purpose, attempt and interrupt.
    "DeliveryIdentity": {
        "approvals/room_questions:_identity",
        "approvals/room_waits:_identity",
        "conversation_runs/commands:command_identity",
        "services/ag_ui_deferred_delivery:_prepare",
        "services/ag_ui_deferred_delivery:seal_ag_ui_delivery",
    },
    "open_delivery": {
        "approvals/room_questions:load_room_answer",
        "approvals/room_waits:load_room_resume",
        "conversation_runs/commands:load_command",
        "services/ag_ui_deferred_delivery:_prepare",
    },
    "command_identity": {
        "conversation_runs/commands:load_command",
        "conversation_runs/commands:store_command",
        "services/room_work_resume:admit_room_resume",
    },
}


class _GateReferences(ast.NodeVisitor):
    def __init__(self, tree: ast.Module, module: str) -> None:
        self.aliases = {
            name.asname: name.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for name in node.names
            if name.asname
        }
        self.module = module
        self.owner: list[str] = []
        self.sites: dict[str, set[str]] = defaultdict(set)

    def _record(self, name: str) -> None:
        if name in EXPECTED:
            self.sites[name].add(f"{self.module}:{'.'.join(self.owner) or '<module>'}")

    def _name(self, node: ast.expr) -> str:
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        return ""

    def visit_FunctionDef(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> None:
        self.owner.append(node.name)
        self.generic_visit(node)
        self.owner.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor dispatch
    visit_ClassDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor dispatch

    def visit_Call(self, node: ast.Call) -> None:
        # Count constructors (and their named constructor) without type annotations.
        if isinstance(node.func, ast.Attribute) and node.func.attr == "from_context":
            self._record(self._name(node.func.value))
        if self._name(node.func) in {
            "insert",
            "update",
            "bulk_insert_mappings",
            "bulk_update_mappings",
        }:
            target = node.args[0] if node.args else None
            if isinstance(node.func, ast.Attribute) and self._name(node.func.value) == "__table__":
                target = node.func.value
            if isinstance(target, ast.Attribute) and target.attr == "__table__":
                target = target.value
            if target is not None and self._name(target) == "RoomMessage":
                self._record("RoomMessage")
        self._record(self._name(node.func))
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and (name := self._name(node)).islower():
            self._record(name)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load) and node.attr.islower():
            self._record(node.attr)
        self.generic_visit(node)


def gate_references(module: str, source: str) -> dict[str, set[str]]:
    tree = ast.parse(source)
    finder = _GateReferences(tree, module)
    finder.visit(tree)
    return dict(finder.sites)


def discover(app: Path) -> dict[str, set[str]]:
    found = {symbol: set() for symbol in EXPECTED}
    for path in app.rglob("*.py"):
        module = path.relative_to(app).with_suffix("").as_posix()
        for symbol, owners in gate_references(module, path.read_text(encoding="utf-8")).items():
            found[symbol].update(owners)
    return found
