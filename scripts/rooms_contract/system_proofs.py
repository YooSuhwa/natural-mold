"""Review the identity arguments at each trust-boundary call in its actual lexical scope."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass

from .system_scan import scope_nodes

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
FORWARDED = {
    "guardrails.pinning._latest_pinned": (
        "RoomAssignmentRun.assignment_id == context.assignment_id",
        "RoomAssignmentRun.binding_id == context.binding_id",
    ),
    "conversation_gate.room_delivery.require_admitted_room_message": (
        "_message_policy(db, message, actor, agent_ids, authz, command_id=None)",
    ),
    "conversation_gate.room_delivery.check_deferred_room_message": (
        "command.actor_user_id != request.requester_user_id",
        "RoomMessage.id == request.message_id",
        "_message_policy(db, message, actor, _original_targets(message), authz, "
        "command_id=command.id)",
    ),
    "conversation_gate.room_delivery.assignment_message_policy": (
        "_recipient_command(db, actor, assignment, task, targets, authz)",
        "_message_policy(db, message, actor, targets, authz, command_id=command_id)",
    ),
    "conversation_gate.room_delivery._message_policy": (
        "message.policy_semantic_digest != semantics",
        "message.policy_semantic_digest == semantics",
        "message.detector_version != policy.detector_version",
    ),
    "authz.room_execution_scope._resolve": (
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
        "_answer_entry(kind, interrupt, decision)",
        "admit_private_delivery(db, _identity(row), {**decision, 'slot': _slot_digest(interrupt)})",
    ),
    "approvals.room_questions.load_room_answer": (
        "_checked_interrupt(db, row, context)",
        "answer.pop('slot', None) != _slot_digest(interrupt)",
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
        "RunConversationTarget(row.conversation_id, row.agent_id, context)",
        "resolve_agent_context(db, row.conversation_id, user, context=context)",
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
        "admit_room_resume_execution(db, target)",
        "RoomResumeInput(target, run.id, intent.id)",
        "bind_room_queue_run(db, target, run, input_id=queued.id)",
        "enqueue_run(db, child, run_id=run.id, input_id=queued.id)",
    ),
}


def matching_uses(body: list[ast.stmt], expression: str) -> list[ast.expr]:
    """Find only the reviewed value use, ignoring whitespace, comments and line shifts."""
    expected = ast.dump(ast.parse(expression, mode="eval").body)
    return [
        node
        for node in scope_nodes(body)
        if isinstance(node, (ast.Call, ast.Compare)) and ast.dump(node) == expected
    ]
