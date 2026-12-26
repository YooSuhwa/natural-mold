"""Bind a consumed root approval to its unique public issuance for this projection."""

from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from uuid import UUID

from ag_ui.core import AssistantMessage

from app.schemas.ag_ui_snapshot import AgUiApprovalDecision, AgUiSnapshot


@dataclass(frozen=True, slots=True)
class ApprovalIssuance:
    tenant_id: UUID
    thread_id: str
    run_id: str
    tool_name: str
    decision: AgUiApprovalDecision
    resumed_run: tuple[str, str] | None = None


def bound_approvals(
    snapshot: AgUiSnapshot,
    tenant_id: UUID,
    verified_ids: Collection[str],
    issuances: Mapping[str, ApprovalIssuance],
) -> dict[str, ApprovalIssuance]:
    if not issuances or snapshot.thread_id not in verified_ids:
        return {}
    messages = Counter(m.id for m in snapshot.messages)
    links = {link.message_id: link for link in snapshot.message_links}
    counts = Counter(link.message_id for link in snapshot.message_links)
    calls = Counter(
        call.id
        for message in snapshot.messages
        if isinstance(message, AssistantMessage)
        for call in message.tool_calls or ()
    )
    decisions = Counter(d.tool_call_id for d in snapshot.approval_decisions)
    by_call = {d.tool_call_id: d for d in snapshot.approval_decisions}
    bound = {}
    for message in snapshot.messages:
        if not isinstance(message, AssistantMessage) or message.subagent_run_id is not None:
            continue
        link = links.get(message.id)
        if (
            not link
            or link.subagent_run_id is not None
            or link.parent_tool_call_id is not None
            or link.physical_run_id not in verified_ids
            or messages[message.id] != 1
            or counts[message.id] != 1
        ):
            continue
        for call in message.tool_calls or ():
            proof = issuances.get(call.id)
            if (
                proof
                and proof.tenant_id == tenant_id
                and proof.thread_id == snapshot.thread_id
                and proof.run_id == link.run_id
                and proof.tool_name == call.function.name
                and proof.decision.physical_run_id == link.physical_run_id
                and proof.decision.message_id == message.id
                and proof.decision.subagent_run_id is None
                and calls[call.id] == decisions[call.id] == 1
                and proof.decision == by_call[call.id]
            ):
                bound[call.id] = proof
    return bound
