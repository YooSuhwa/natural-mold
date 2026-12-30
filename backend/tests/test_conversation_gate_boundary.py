"""Register every conversation admission caller and first body writer before adding a route."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path
from typing import get_args

from app.conversation_runs.sources import AGENT_SOURCES
from app.services.ag_ui_start_input import StartOperation
from tests.app_sources import app_sources_with

APP = Path(__file__).resolve().parents[1] / "app"

CALLERS = {
    "persist_authorized_job": {
        "services/independent_jobs:_accept_authorized_job",
        "services/moldy_tasks:start_task",
    },
    "admit_unenforced": set(),
    "admit_input": {
        "agent_api/run_acceptance:create_run_row",
        "agent_runtime/trigger_execution_claim:claim_trigger_run",
        "conversation_runs/inbox:admit_inbox_post",
        "security/ag_ui_delivery_envelope:admit_private_delivery",
        "security/ag_ui_delivery_envelope:open_delivery",
        "services/conversation_run_steer_rollover:queue_at_end",
        "services/agent_execution_acceptance:admit_chat_execution",
        "services/independent_jobs:persist_authorized_job",
        "team/access:screen_message",
        "workflows/agent_step:prepare",
        "workflows/runner:_checked_inputs",
    },
    "post_to_inbox": {
        "services/conversation_run_steers:accept_checked_steer",
        "services/conversation_run_queue_promotion:apply_pending_input",
        "conversation_runs/inbox:admit_inbox_post",
        "services/ag_ui_start:accept_start",
        "services/room_assignment_inbox:deliver_room_input",
        "services/room_work_resume:admit_room_resume",
    },
    "admit_inbox_post": {
        "team/activation:activate",
        "async_tasks/results:deliver_result",
        "async_tasks/service:update_task",
        "conversation_messages/service:send",
        "conversation_messages/service:send_reply",
        "conversation_runs/commands:store_command",
        "services/ag_ui_start:accept_start",
        "services/conversation_run_queue_promotion:apply_pending_input",
        "services/conversation_run_steers:submit_user_steer",
        "services/independent_jobs:persist_authorized_job",
    },
    "seal_delivery": {"security/ag_ui_delivery_envelope:admit_private_delivery"},
    "open_delivery": {
        "team/continuation:_claim_reply",
        "services/room_automations:fire",
        "services/room_peer_child:current_peer_question",
        "approvals/room_questions:read_sealed_room_answer",
        "approvals/room_waits:load_room_resume",
        "conversation_runs/commands:load_command",
        "services/ag_ui_deferred_delivery:_prepare",
    },
    "read_sealed_room_answer": {
        "approvals/room_questions:load_room_answer",
        "services/room_work_resume:admit_room_resume",
    },
    "inspect_room_text": {
        "services/room_answer_commands:prepare_room_answer",
        "services/room_followups:prepare_room_followup",
        "services/room_message_commands:prepare_message",
        "services/room_metadata:prepare_room_metadata",
    },
    "admit_private_delivery": {
        "team/continuation:reserve_reply",
        "services/room_automations:create",
        "services/room_peer_delegations:admit_peer_question",
        "services/room_peer_reply:record_child_reply",
        "approvals/room_waits:decide_room_approval",
        "approvals/room_questions:_answer",
        "conversation_runs/commands:store_command",
        "services/ag_ui_deferred_delivery:seal_ag_ui_delivery",
        "services/room_work_resume:admit_room_resume",
    },
    "seal_ag_ui_delivery": {
        "services/ag_ui_accept_resume:accept_resume",
        "services/ag_ui_fork:accept_fork",
    },
    "admit_chat_execution": {
        "team/activation:activate",
        "services/ag_ui_accept_resume:accept_resume",
        "services/ag_ui_fork:accept_fork",
        "services/builder_legacy_history:record_legacy_builder_pause",
        "services/conversation_resume_execution:resume_conversation",
        "services/conversation_run_queue_claim:claim_next_input",
        "services/independent_jobs:persist_authorized_job",
        "team/wakeup:queue_reply",
    },
    "accept_owned_execution": {
        "services/agent_execution_acceptance:admit_chat_execution",
        "agent_api/run_acceptance:create_run_row",
        "agent_runtime/trigger_execution_invoke:invoke_trigger_run",
        "workflows/agent_step:prepare",
    },
}

FIRST_WRITERS = {
    "Admitted": {"conversation_gate/ingress:_proof"},
    "AdmittedRoomText": {"conversation_gate/room_text:inspect_room_text"},
    "RoomMessage": {"services/room_message_commands:apply_message"},
    "RoomMessageVersion": {"services/room_message_versions:append_message_version"},
    "RoomSupplement": {"services/room_followups:apply_room_followup"},
    "RoomInstructionVersion": {"services/room_metadata:apply_room_metadata"},
    "record_room_input": {"conversation_runs/inbox:post_to_inbox"},
    "record_room_resume_input": {"conversation_runs/inbox:post_to_inbox"},
    "_record_post": {"conversation_runs/inbox:post_to_inbox"},
    "_post_agent_input": {"conversation_runs/inbox:_record_post"},
    "ConversationRunInput": {
        "conversation_gate/room_delivery:record_room_input",
        "services/conversation_run_queue_persistence:enqueue_input_with_result",
        "services/conversation_run_queue_persistence:persist_direct_input",
        "services/conversation_goal_worker:enqueue_reserved_followup",
    },
    "ConversationRunSteer": {
        "services/conversation_run_steers:admit_agent_steer",
        "services/conversation_run_steers:admit_steer",
    },
    "AgUiCommandReceipt": {"services/ag_ui_commands:bind_command"},
    "enqueue_input": set(),
    "enqueue_input_with_result": {
        "conversation_runs/inbox:_post_agent_input",
        "conversation_runs/inbox:_record_post",
        "services/conversation_run_queue_persistence:enqueue_input",
        "services/conversation_run_steer_rollover:queue_at_end",
    },
    "persist_direct_input": {
        "conversation_runs/inbox:_record_post",
        "services/room_work_resume:record_room_resume_input",
    },
    "admit_steer": {"conversation_runs/inbox:_record_post"},
    "admit_agent_steer": {"conversation_runs/inbox:_post_agent_input"},
    "input_payload=": {
        "services/conversation_gate_queue_display:_project_conversation_references",
        "services/conversation_gate_queue_display:visible_queue_inputs",
        "services/conversation_gate_queue_display:_project_queue_choices",
        "conversation_runs/commands:discard_command",
        "services/conversation_run_delivery:_forget_refused_input",
        "services/conversation_run_queue_mutations:edit_pending_input",
        "services/conversation_run_queue_promotion:apply_pending_input",
    },
    "delivery_encrypted=": {"services/ag_ui_delivery_scope:clear_private_delivery"},
    "answer_encrypted=": {
        "services/room_peer_reply:record_child_reply",
        "approvals/room_questions:_answer",
        "approvals/room_questions:link_room_answer",
        "approvals/room_questions:retire_question_slots",
        "approvals/room_waits:cancel_assignment_approvals",
    },
    "room_resume_encrypted=": {
        "approvals/room_waits:decide_room_approval",
        "approvals/room_waits:link_room_resume",
        "approvals/room_waits:cancel_assignment_approvals",
    },
    "assistant_initial_text=": {"services/assistant_conversation:create_manual_handoff"},
    "BuilderSession": {"services/builder_session_service:create_session"},
    "SkillBuilderSession": {"services/skill_builder_service:create_session"},
    "MessageAttachment": {"routers/uploads:create_upload", "workflows/agent_step:_attach_files"},
    "MessageFeedback": {"routers/feedback:upsert_feedback"},
    "ConversationGoal": {"services/conversation_goal_service:save_goal"},
    "ConversationPinnedSummary": {"services/conversation_pinned_summary_service:pin_summary"},
    "WorkflowSchedule": {"workflows/starts:create_schedule"},
}

COLUMN_OWNERS = {
    "title": {"Conversation"},
    "comment": {"MessageFeedback"},
    "input_message": {"AgentTrigger"},
    "inputs": {"WorkflowSchedule"},
    "reason": {"ApprovalRequest"},
    "output": {"ApprovalRequest", "WorkflowStepRun"},
    "lines": {"MemoryProfileDoc"},
}
DEFERRED_SURFACES = {
    "Conversation": {
        "services/chat/chat_execution_preparation:create_conversation",
        "services/room_assignment_inbox:_bind_attempt",
    },
    "title=": {
        "services/chat/conversation_mutations:update_conversation",
        "services/chat/conversation_mutations:maybe_set_auto_title",
        "services/chat/chat_execution_preparation:promote_draft_conversation",
        "services/conversation_goal_service:save_goal",
        "services/memory_service:apply_shape",
    },
    "conversation_title_from_content": {
        "services/builder_conversation:bind_builder_conversation",
        "services/chat/chat_execution_preparation:promote_draft_conversation",
        "services/chat/conversation_mutations:maybe_set_auto_title",
        "services/conversation_run_delivery:_forget_refused_input",
        "services/independent_jobs:persist_authorized_job",
    },
    "record_conversation_audit.title": {
        "routers/conversation_crud:create_conversation",
        "routers/conversation_crud:create_draft_conversation",
        "routers/conversation_crud:delete_conversation",
        "routers/conversation_crud:mark_conversation_read",
        "routers/conversation_crud:update_conversation",
        "routers/conversation_side_chats:create_side_chat",
        "routers/conversation_side_chats:save_side_chat",
        "routers/conversation_transcript:switch_branch",
    },
    "conversation_audit.target_name": {
        "services/conversation_audit_service:record_conversation_audit",
        "routers/shares:create_share",
        "routers/shares:revoke_share",
        "routers/shares:update_share",
    },
    "comment=": {"routers/feedback:upsert_feedback"},
    "AgentTrigger": {
        "services/trigger_control_service:create_trigger",
        "services/moldy_briefings:command",
    },
    "AgentTriggerRun": {"services/trigger_schedule_service:start_trigger_run"},
    "input_message=": {"services/trigger_control_service:update_trigger"},
    "inputs=": {"workflows/starts:update_schedule"},
    "InputRespondParams": {
        "approvals/inbox:_respond",
        "approvals/room_questions:load_room_answer",
        "approvals/room_waits:load_room_resume",
        "conversation_gate/room_resume:from_checkpoint",
        "conversation_runs/commands:_respond_input",
        "workflows/chat_resume:resume_one",
    },
    "store_respond": {"services/conversation_resume_execution:resume_conversation"},
    "reason=": {
        "approvals/registrations:decide",
        "approvals/emergency:_cancel_approvals",
        "approvals/inbox:close",
        "approvals/room_waits:cancel_assignment_approvals",
        "approvals/room_waits:retire_other_room_slots",
        "approvals/room_waits:retire_unresumable",
        "approvals/registrations:cancel_pending",
        "approvals/registrations:cancel_pending_row",
        "approvals/service:claim",
        "approvals/service:claim_business",
        "services/independent_job_cancellation:request_job_cancellation",
        "workflows/approvals:cancel_for_run",
    },
    "output=": {
        "workflows/approvals:settle",
        "workflows/approvals:_settle_unknown",
        "workflows/tool_waits:_record",
    },
    "MemoryRecord": {
        "services/memory_consolidation:apply_proposal",
        "services/memory_service:approve_memory_proposal",
        "services/memory_service:create_memory_record",
    },
    "MemoryProfileDoc": {"services/memory_profile:_save"},
    "lines=": {"services/memory_profile:_save", "services/memory_profile:drop_sources"},
    "check_memory_text": {"services/memory_service:check_text"},
    "update_memory_record": {"routers/memory:update_memory"},
}
REGISTERED = CALLERS | FIRST_WRITERS | DEFERRED_SURFACES
REFERENCES = (
    CALLERS.keys()
    | {name for name in FIRST_WRITERS if name[0].islower() and not name.endswith("=")}
    | {"_record_post", "_post_agent_input"}
)


class WriterCalls(ast.NodeVisitor):
    def __init__(self, tree: ast.Module) -> None:
        imports = [
            item
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for item in node.names
        ]
        self.imports = {item.name for item in imports}
        self.aliases = {item.asname: item.name for item in imports if item.asname}
        self.sites: set[tuple[str, str]] = set()
        self.owner = "<module>"

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        previous, self.owner = self.owner, node.name
        self.generic_visit(node)
        self.owner = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def _name(self, node: ast.expr) -> str:
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        return node.attr if isinstance(node, ast.Attribute) else ""

    def _register(self, symbol: str) -> None:
        if symbol in REGISTERED:
            self.sites.add((symbol, self.owner))

    def visit_Name(self, node: ast.Name) -> None:
        symbol = self._name(node)
        if isinstance(node.ctx, ast.Load) and symbol in REFERENCES:
            self._register(symbol)

    def visit_Call(self, node: ast.Call) -> None:
        name = self._name(node.func)
        self._register(name)
        if (
            isinstance(node.func, ast.Attribute)
            and name
            in {
                "model_validate",
                "model_validate_json",
                "model_validate_strings",
                "model_construct",
            }
            and self._name(node.func.value) == "InputRespondParams"
        ):
            self._register("InputRespondParams")
        if name == "insert":
            table = (
                node.args[0]
                if node.args
                else (node.func.value if isinstance(node.func, ast.Attribute) else None)
            )
            if isinstance(table, ast.Attribute) and table.attr == "__table__":
                table = table.value
            if table is not None:
                self._register(self._name(table))
        if name == "record_conversation_audit" and any(k.arg == "title" for k in node.keywords):
            self._register("record_conversation_audit.title")
        if name == "record_self_event":
            fields = {k.arg: k.value for k in node.keywords}
            kind = fields.get("target_type")
            if (
                isinstance(kind, ast.Constant)
                and kind.value == "conversation"
                and "target_name" in fields
            ):
                self._register("conversation_audit.target_name")
        if name == "values":
            for field in node.keywords:
                if field.arg:
                    self._column(field.arg)
        self.generic_visit(node)

    def _column(self, name: str) -> None:
        owners = COLUMN_OWNERS.get(name)
        if owners is None or owners <= self.imports:
            self._register(f"{name}=")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Store):
            self._column(node.attr)
        elif node.attr in REFERENCES:
            self._register(node.attr)
        self.generic_visit(node)


def _sites(source: str) -> set[tuple[str, str]]:
    tree = ast.parse(source)
    finder = WriterCalls(tree)
    finder.visit(tree)
    return finder.sites


def _names_of_sites() -> set[str]:
    """Collect the names of which a module has at least one if ``_sites`` finds anything in it."""
    names = {"record_conversation_audit", "record_self_event"}
    for symbol in REGISTERED:
        if symbol.endswith("="):
            column = symbol.removesuffix("=")
            names |= COLUMN_OWNERS.get(column, {column})
        elif "." not in symbol:
            names.add(symbol)
    return names


def test_registered_admission_callers_and_first_writers() -> None:
    found: dict[str, set[str]] = defaultdict(set)
    for path, source in app_sources_with(_names_of_sites()):
        for symbol, function in _sites(source):
            found[symbol].add(f"{path.removesuffix('.py')}:{function}")

    assert {symbol: found[symbol] for symbol in REGISTERED} == REGISTERED


def test_boundary_scanner_handles_aliased_and_qualified_storage() -> None:
    source = """
from app.conversation_runs.inbox import post_to_inbox as store
from app.models import ConversationRunInput as Row
from sqlalchemy import insert as insert_row
def new_entry(db, post, models):
    store(db, post)
    bypass = models.seal_delivery
    other_callback = models.persist_direct_input
    insert_row(Row)
    models.MessageAttachment.__table__.insert()
    models.ConversationRunSteer()
    post.input_payload = {}
    db.values(delivery_encrypted='new')
"""
    assert _sites(source) == {
        (name, "new_entry")
        for name in (
            "post_to_inbox",
            "seal_delivery",
            "persist_direct_input",
            "ConversationRunInput",
            "ConversationRunSteer",
            "MessageAttachment",
            "input_payload=",
            "delivery_encrypted=",
        )
    }


def test_new_room_answer_reader_and_first_writer_require_registration() -> None:
    source = """
from app.schemas.conversation_resume import InputRespondParams as Reply
from app.security.ag_ui_delivery_envelope import open_delivery as unseal
async def copy_answer(db, identity, blob, models, row):
    data = await unseal(db, identity, blob)
    reply = Reply.model_validate(data)
    row.answer_encrypted = blob
    db.add(models.RoomMessageVersion(body=data))
    return reply
"""
    owners = _sites(source)
    assert owners == {
        ("open_delivery", "copy_answer"),
        ("InputRespondParams", "copy_answer"),
        ("answer_encrypted=", "copy_answer"),
        ("RoomMessageVersion", "copy_answer"),
    }
    assert all(f"services/room_copy:{owner}" not in REGISTERED[symbol] for symbol, owner in owners)


def test_new_command_and_sender_types_require_an_admission_decision() -> None:
    assert set(get_args(StartOperation.__value__)) == {"send", "edit", "regenerate", "retry"}
    assert set(AGENT_SOURCES) == {
        "subagent_result",
        "parent_instruction",
        "conversation_message",
        "conversation_reply",
    }


def test_every_moldy_chat_preset_has_a_registered_first_surface() -> None:
    first_surface = {
        "conversation": "admit_inbox_post",
        "room": "inspect_room_text",
        "quote": "admit_inbox_post",
        "settingsTest": "admit_inbox_post",
        "settingsAssistant": "admit_inbox_post",
        "agentBuilder": "BuilderSession",
        "skillBuilder": "SkillBuilderSession",
        "pendingAgent": "assistant_initial_text=",
        "workflowEditor": "admit_inbox_post",
        "shared": "read_only",
    }
    chat = APP.parents[1] / "frontend/src/components/chat/moldy-chat.tsx"
    assert (
        set(re.findall(r"""\bcase\s+['"]([\w]+)['"]\s*:""", chat.read_text()))
        == first_surface.keys()
    )
    assert set(first_surface.values()) - {"read_only"} <= REGISTERED.keys()
