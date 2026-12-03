"""Review the identity arguments at each trust-boundary call in its actual lexical scope."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass

from .system_connections import FORWARDED as CONNECTION_FORWARDED
from .system_controls import FORWARDED as CONTROL_FORWARDED
from .system_outputs import FORWARDED as OUTPUT_FORWARDED
from .system_scan import scope_nodes
from .system_supplements import FORWARDED as SUPPLEMENT_FORWARDED
from .system_timeline import FORWARDED as TIMELINE_FORWARDED

# The command state also matters for these calls. A fresh admission has no command,
# and an accepted input inherits the recorded command only on an eligible retry.
INPUT_POLICY_CALLS = frozenset(
    {"require_admitted_room_message", "check_deferred_room_message", "assignment_message_policy"}
)

# These APIs verify a persisted actor, run or admitted input before a handoff.
# Dispatchers and jobs are audited independently of the constructor signatures.
AUTHORITY_CALLS = (
    frozenset(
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
        }
    )
    | INPUT_POLICY_CALLS
)


@dataclass(frozen=True, order=True)
class ProofCall:
    function: str
    arguments: str
    use: str


def _conditions(node: ast.AST, parents: dict[ast.AST, ast.AST], *, room_only: bool) -> list[str]:
    conditions = []
    while parent := parents.get(node):
        if isinstance(parent, (ast.If, ast.IfExp)):
            test = ast.unparse(parent.test)
            if not room_only or "room" in test.lower():
                yes = node is parent.body if isinstance(parent, ast.IfExp) else node in parent.body
                conditions.append(("if " if yes else "unless ") + test)
        node = parent
    return list(reversed(conditions))


def _function_name(node: ast.expr, imports: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return imports.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def proof_invocations(body: list[ast.stmt]) -> list[tuple[ast.Call, ProofCall]]:
    """Associate a call with its awaited result, physical arguments and dispatch branch."""
    nodes = list(scope_nodes(body))
    parents = {child: parent for parent in nodes for child in ast.iter_child_nodes(parent)}
    imports = {
        alias.asname or alias.name: alias.name
        for node in nodes
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    choices: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for node in nodes:
        if not isinstance(node, ast.Assign):
            continue
        symbol = _function_name(node.value, imports)
        if symbol is None or symbol not in AUTHORITY_CALLS:
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                choices[target.id].append((symbol, _conditions(node, parents, room_only=False)))
    edges = []
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        name = _function_name(node.func, imports)
        if name is None:
            continue
        options = [(name, [])] if name in AUTHORITY_CALLS else choices.get(name, [])
        if not options:
            continue
        args = [ast.unparse(arg) for arg in node.args]
        args.extend(sorted(ast.unparse(keyword) for keyword in node.keywords))
        awaited = parents.get(node)
        parent = parents.get(awaited) if isinstance(awaited, ast.Await) else None
        if isinstance(parent, ast.IfExp):
            parent = parents.get(parent)
        match parent:
            case ast.Assign(targets=targets):
                use = "=".join(ast.unparse(target) for target in targets)
            case ast.AnnAssign(target=target):
                use = ast.unparse(target)
            case ast.Return():
                use = "return"
            case ast.Expr():
                use = "validate"
            case None:
                use = "unawaited"
            case _:
                use = ast.unparse(parent)
        for function, selected in options:
            conditions = _conditions(node, parents, room_only=function not in INPUT_POLICY_CALLS)
            conditions.extend(selected)
            edge = ProofCall(function, ", ".join(args), " | ".join([use, *conditions]))
            edges.append((node, edge))
    return edges


def proof_calls(body: list[ast.stmt]) -> list[ProofCall]:
    return sorted(edge for _, edge in proof_invocations(body))


# Required uses of a newly resolved proof. A matching constructor earlier in the
# function cannot authorize sending an unrelated context to one of these consumers.
EXECUTION_FORWARDED = {
    "conversation_runs.jobs._bound_job_type": (
        "verified_control_version(row.control_pin, present=row.has_control_pin)",
        "room_job_type(row.admission_detector_version, room_text=policy.surface == 'room_text', "
        "control_version=version)",
    ),
    "services.room_journal.command_digests": (
        "receipt_digests(actor.tenant_id, canonical, prohibit_original=True)",
    ),
    "services.room_journal._lookup": (
        "RoomCommandReceipt.actor_user_id == actor.user_id",
        "compare_digest(receipt.request_digest, digests.select(receipt.digest_version)[1])",
    ),
    "services.room_journal.append_event": (
        "lock_journal_writer(db, actor, room_id)",
        "revision.receipt_id != origin_id",
        "RoomRequest.requester_user_id == recipient_user_id",
        "wake.announce(db, room_wake_key(room_id))",
    ),
    "services.room_commands.submit_room_command": (
        "await _authorize(db, actor, authz, room_id, command, refs) != period_id",
        "finish_command(db, receipt, await apply(receipt))",
    ),
    "services.room_assignment_status_journal._anchor": (
        "c.actor_user_id == r.requester_user_id",
        "c.member_period_id == r.member_period_id",
        "e.origin_id == c.id",
        "a.id == source.assignment_id",
    ),
    "services.room_assignment_status_journal._append_status": (
        "anchor.requester_user_id if private else None",
        "row.wait_reason if private else None",
    ),
    "services.room_wait_event_source.append_wait_event": (
        "row.recipient_user_id != anchor.requester_user_id",
        "physical.run_id == origin.scalar_subquery()",
        "not anchor.private_period_active",
        "physical.assignment_id == row.assignment_id",
    ),
    "guardrails.pinning._latest_pinned": (
        "RoomAssignmentRun.assignment_id == context.assignment_id",
        "RoomAssignmentRun.binding_id == context.binding_id",
    ),
    "conversation_gate.room_delivery.require_admitted_room_message": (
        "read_execution_text(db, message, message.current_version)",
        "_message_policy(db, message, source, actor, agent_ids, authz, command_id=None)",
    ),
    "conversation_gate.room_delivery._check_product_agents": (
        "lock_room_agent_trees(db, actor, room_id, agent_ids)",
        "require_room_text_middleware(row.middleware_configs)",
    ),
    "conversation_gate.room_delivery.check_room_retry_input": (
        "message.current_version != version",
        "check_room_control_input(db, message, actor=actor, agent_id=agent_id, authz=authz, "
        "command_id=command_id, version=version)",
    ),
    "conversation_gate.room_delivery.check_room_control_input": (
        "read_execution_text(db, message, version)",
        "(locker.tenant_id, locker.org_id) != (actor.tenant_id, actor.org_id)",
        "_check_product_agents(db, locker, message.room_id, [agent_id])",
        "_message_policy(db, message, source, actor, source.agent_ids, authz, "
        "command_id=command_id)",
    ),
    "conversation_gate.room_delivery.check_deferred_room_message": (
        "command.actor_user_id != request.requester_user_id",
        "RoomMessage.id == request.message_id",
        "read_execution_text(db, message, version)",
        "_message_policy(db, message, source, actor, source.agent_ids, authz, "
        "command_id=command.id)",
    ),
    "conversation_gate.room_delivery.assignment_message_policy": (
        "read_execution_text(db, message, assignment.input_version)",
        "_recipient_command(db, actor, assignment, task, source, authz)",
        "_message_policy(db, message, source, actor, source.agent_ids, authz, "
        "command_id=command_id)",
    ),
    "conversation_gate.room_delivery._message_policy": (
        "source.policy_semantic_digest != semantics",
        "source.policy_semantic_digest == semantics",
        "source.detector_version != policy.detector_version",
    ),
    "conversation_gate.room_message_source.read_execution_text": (
        "RoomMessageVersion.message_id == message.id",
        "RoomMessageVersion.version == version",
        "RoomCommandReceipt.id == revision.receipt_id",
        "verify_room_message_version(message, revision, receipt)",
    ),
    "conversation_gate.room_message_source.verify_room_message_version": (
        "revision.receipt_id != receipt.id",
        "receipt.actor_user_id != message.author_user_id",
        "receipt.member_period_id != message.member_period_id",
        "verify_room_text_digest(scope, text=revision.body, "
        "policy_version=revision.policy_version, "
        "semantic_digest=revision.policy_semantic_digest, detector=revision.detector_version, "
        "digest=revision.body_digest)",
    ),
    "conversation_gate.room_text.admitted_room_text": (
        "_validated(scope, proof)",
        "RoomMemberPeriod.id == scope.member_period_id",
        "recheck_room_policy(db, scope.tenant_id, proof.policy)",
    ),
    "conversation_gate.room_instructions.read_run_instructions": (
        "_approved_version(db, context.tenant_id, context.org_id, context.room_id, "
        "context.instruction_version_id)",
    ),
    "services.room_task_controls.authorize_task_control": (
        "RoomPostAudience(request.message_id)",
        "state.period.id != request.member_period_id",
        "original_roster != state.roster.id",
    ),
    "services.room_message_command_access.authorize_message_command": (
        "message.authored_in_period(actor.user_id, period)",
    ),
    "services.room_message_versions.append_message_version": (
        "message.authored_in_period(actor.user_id, receipt.member_period_id)",
    ),
    "services.room_message_public_origin.has_public_message_origin": (
        "receipt.member_period_id == message.member_period_id",
        "event.origin_id == receipt.id",
        "event.message_id == revision.message_id",
    ),
    "authz.room_execution_scope._resolve": (
        "await load_run_control_version(db, run) if run is not None else None",
        "state.period.id != request.member_period_id",
        "state.roster.id != assignment.room_agent_id",
    ),
    "services.room_work._target": (
        "require_room_writable(state)",
        "state.period.id != member_period_id",
    ),
    "services.room_work_lifecycle._check_lifecycle": (
        "state.period.id != request.member_period_id",
        "state.roster.id != assignment.room_agent_id",
    ),
    "approvals.room_questions.answer_room_connection": (
        "_answer(db, wait_id, actor, 'connection', {'action': action, 'attempt': attempt})",
    ),
    "approvals.room_questions.select_room_question_option": (
        "_answer(db, wait_id, actor, 'question', {'option_index': option_index})",
    ),
    "approvals.room_questions._answer": (
        "_checked_interrupt(db, row, context)",
        "verify_room_answer_decision(db, row, interrupt, decision, context=context)",
        "_answer_entry(kind, interrupt, decision)",
        "admit_private_delivery(db, _identity(row), {**decision, 'slot': _slot_digest(interrupt)})",
    ),
    "approvals.room_questions.load_room_answer": (
        "_checked_interrupt(db, row, context)",
        "read_sealed_room_answer(db, row, context=context)",
        "answer.get('slot') != _slot_digest(interrupt)",
        "verify_room_answer_decision(db, row, interrupt, answer, context=context)",
        "_answer_entry(row.kind, interrupt, answer)",
    ),
    "approvals.room_waits.decide_room_approval": ("_checked_interrupt(db, row, context)",),
    "approvals.room_waits.load_room_resume": ("_checked_interrupt(db, row, context)",),
    "approvals.room_recording.record_parked_room_run": (
        "acquire_execution_proof(db, room_context)",
        "record_room_wait(db, run, room_context, new_approvals=new_approvals)",
    ),
    "authz.room_work_audience._require_wait": (
        "(proof.room_id, proof.request_id, proof.assignment_id, proof.member_period_id) "
        "!= (room_id, target.request_id, target.assignment_id, period_id)",
    ),
    "services.conversation_run_queue_worker.dispatch_next_for_conversation": (
        "verified_control_version(run_metadata.get(ROOM_CONTROL_METADATA_KEY), "
        "present=ROOM_CONTROL_METADATA_KEY in run_metadata)",
        "conversation_run_queue_service.claim_next_input(db, conversation_id=conversation_id, "
        "context=context)",
    ),
    "services.conversation_run_queue_worker_metadata.authorize_queue_target": (
        "AuthorizedQueueTarget(run, context)",
        "context.user_id != identity.user_id",
        "context.agent_id != identity.agent_id",
    ),
    "services.conversation_run_prepared_recovery._terminalize": (
        "RunConversationTarget(row.conversation_id, row.agent_id, context)",
    ),
    "services.conversation_run_recovery._recover": (
        "bind_configured_room_news(db, run, room_context, selected_room_news(cfg.tools_config), "
        "recovering=True)",
        "RunConversationTarget(row.conversation_id, row.agent_id, context)",
        "resolve_agent_context(db, row.conversation_id, user, context=context, "
        "room_text_policy=room_gate if room_gate is not None "
        "and room_gate.surface == 'room_text' else None)",
    ),
    "services.room_assignment_inbox.deliver_room_input": (
        "request.member_period_id != period.id",
        "RoomAssignmentInput(execution, delivery.id)",
    ),
    "services.room_assignment_interrupt.park_room_interrupt": (
        "record_room_wait(db, run, context, new_approvals=approvals)",
    ),
    "services.room_work.dispatch_room_assignment": (
        "admit_room_resume(db, execution, assignment_id=assignment.id, conversation=conversation)",
    ),
    "services.room_work_commands._terms": ("period.id != scope.request.member_period_id",),
    "services.room_work_consent.recheck_room_command_consent": (
        "period.id != request.member_period_id",
        "consent_terms(db, context, request, target, authz=authz)",
    ),
    "services.room_work_resume.admit_room_resume": (
        "checked_question_answer(db, intent, slot, decision, policy, context=target)",
        "check_tool_resume_admission(db, target, intent, slot, params, policy)",
        "room_job_type(queued.admission_detector_version, room_text=policy.surface == 'room_text', "
        "control_version=child.control_version)",
        "admit_room_resume_execution(db, target)",
        "RoomResumeInput(target, run.id, intent.id)",
        "bind_room_queue_run(db, target, run, input_id=queued.id)",
        "enqueue_run(db, child, run_id=run.id, input_id=queued.id)",
    ),
}

FORWARD_SECTIONS = (
    EXECUTION_FORWARDED,
    CONNECTION_FORWARDED,
    CONTROL_FORWARDED,
    OUTPUT_FORWARDED,
    SUPPLEMENT_FORWARDED,
    TIMELINE_FORWARDED,
)
FORWARDED = {owner: uses for section in FORWARD_SECTIONS for owner, uses in section.items()}


def matching_uses(body: list[ast.stmt], expression: str) -> list[ast.expr]:
    """Find only the reviewed value use, ignoring whitespace, comments and line shifts."""
    template = ast.parse(expression, mode="eval").body
    expected = ast.dump(template)
    return [
        node
        for node in scope_nodes(body)
        if isinstance(node, type(template)) and ast.dump(node) == expected
    ]
