import json
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal
from uuid import UUID, uuid4

import pytest

from app.agent_runtime import ag_ui_v1_children, ag_ui_v1_issuance
from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.approvals.service import digest
from app.conversation_gate.approval_ids import ApprovalIssuance
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.message_tools import checked_tool_block
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.conversation_gate.snapshot import protect_snapshot
from app.models.conversation_run import ConversationRun
from app.schemas.ag_ui_snapshot import AgUiSnapshot, AgUiSnapshotMessageLink, SkillOutcome
from app.services.ag_ui_snapshot_approval_decisions import match_approval_decisions
from app.services.ag_ui_snapshot_assembly import AssembledSnapshot, Row
from app.services.ag_ui_snapshot_decision_ledger import (
    ConsumedApprovalAction,
    ConsumedApprovalDecision,
)

NAMESPACE = ("tools:delegated-review",)
SOURCE = "original-approval"
RESUME = "accepted-response"
PRIVATE = "private-call-argument-fixture"
NAME = "lookup"
type Decision = tuple[str, dict[str, str], Literal["approve", "edit", "reject"]]


@dataclass
class Transcript:
    parent: ConversationRun
    resumed: ConversationRun
    merged: AssembledSnapshot = field(
        default_factory=lambda: AssembledSnapshot([], [], [], {}, None, set())
    )
    continuations: list[ag_ui_v1_issuance.ToolContinuation] = field(default_factory=list)
    owners: dict[str, str | None] = field(default_factory=dict)

    @property
    def thread(self) -> str:
        return str(self.parent.conversation_id)

    @property
    def child(self) -> str:
        return ag_ui_v1_children.public_subagent_id(self.thread, NAMESPACE)

    def issuer(
        self,
        mid: str,
        args: dict[str, str],
        *,
        owner: str | None = None,
        name: str = NAME,
        raw: str = "provider-private-id",
    ) -> str:
        cid = ag_ui_v1_issuance.public_tool_call_id(SOURCE, owner, mid, raw)
        row: Row = {
            "id": mid,
            "role": "assistant",
            "toolCalls": [
                {
                    "id": cid,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }
        if owner:
            row["subagentRunId"] = owner
        self.merged.messages.append(row)
        self.merged.message_links.append(
            AgUiSnapshotMessageLink(
                message_id=mid,
                physical_run_id=str(self.parent.id),
                run_id=SOURCE,
                subagent_run_id=owner,
            )
        )
        self.continuations.append(
            ag_ui_v1_issuance.ToolContinuation(
                owner=owner,
                raw_id=raw,
                name=name,
                public_id=cid,
                parent_message_id=mid,
                source_message_id=mid,
            )
        )
        return cid

    def ledger(
        self,
        iid: str,
        decisions: Sequence[Decision],
        *,
        child: bool = False,
    ) -> ConsumedApprovalDecision:
        self.owners[iid] = self.child if child else None
        return ConsumedApprovalDecision(
            parent_run_id=self.parent.id,
            resumed_run_id=self.resumed.id,
            source_run_ids=(self.parent.id,),
            interrupt_id=iid,
            namespace=NAMESPACE if child else (),
            args_digest=digest([[name, args] for name, args, _ in decisions]),
            actions=tuple(
                ConsumedApprovalAction(
                    index=i, tool_name=name, decision=decision, display_args_digest=digest(args)
                )
                for i, (name, args, decision) in enumerate(decisions)
            ),
        )

    def decisions(
        self,
        *items: ConsumedApprovalDecision,
        revoked: bool = False,
        sibling: ConversationRun | None = None,
        issuances: dict[str, ApprovalIssuance] | None = None,
        evidence: dict[UUID, dict[str, str]] | None = None,
        skill_results: dict[UUID, dict[str, SkillOutcome | None]] | None = None,
    ) -> list[Row]:
        visibility = ChildVisibility(
            False, frozenset(), frozenset() if revoked else frozenset({NAMESPACE})
        )
        resumes = {self.resumed.id: self.resumed}
        public_ids = {self.parent.id: SOURCE, self.resumed.id: RESUME}
        if sibling:
            resumes[sibling.id] = sibling
            public_ids[sibling.id] = "sibling"
        result = match_approval_decisions(
            items,
            thread_id=self.thread,
            merged=self.merged,
            runs={self.parent.id: self.parent, **resumes},
            public_run_ids=public_ids,
            visibility=dict.fromkeys(public_ids, visibility),
            continuations=dict.fromkeys(resumes, tuple(self.continuations)),
            interrupt_owners={self.parent.id: self.owners},
            approval_arguments=evidence,
            issuances=issuances,
            skill_results=skill_results,
        )
        return [row.model_dump(mode="json", by_alias=True, exclude_none=True) for row in result]


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        ("received", "completed"),
        ("failed", "failed"),
        ("missing", None),
        ("not_final", None),
        ("replayed", None),
        ("wrong_run", None),
        ("wrong_message", None),
        ("wrong_call", None),
        ("wrong_tool", None),
        ("rejected", None),
        ("child", None),
    ],
)
def test_skill_outcome_requires_the_exact_resumed_root_result(
    transcript: Transcript, variant: str, expected: str | None
) -> None:
    from app.services.ag_ui_snapshot_journal import SnapshotRunReplay

    child = variant == "child"
    name = NAME if variant == "wrong_tool" else "execute_in_skill"
    args = {"command": PRIVATE}
    call = transcript.issuer("plan", args, name=name, owner=transcript.child if child else None)
    choice = transcript.ledger(
        "i", [(name, args, "reject" if variant == "rejected" else "approve")], child=child
    )
    replay = SnapshotRunReplay(
        visibility=ChildVisibility(False, frozenset(), frozenset()),
        tool_continuations=tuple(transcript.continuations),
    )
    frame: Row = {
        "type": "TOOL_CALL_END" if variant == "not_final" else "TOOL_CALL_RESULT",
        "toolCallId": call if variant != "wrong_call" else "other",
        "messageId": (
            ag_ui_v1_issuance.public_tool_result_id(call) if variant != "wrong_message" else "other"
        ),
        "content": PRIVATE,
        "metadata": {"moldy": {"isError": variant == "failed"}},
    }
    if child:
        frame["subagentRunId"] = transcript.child
    if variant != "missing":
        replay.observe_skill_result(frame)
    if variant == "replayed":
        replay.observe_skill_result(frame)
    owner = transcript.parent.id if variant == "wrong_run" else transcript.resumed.id
    [decision] = transcript.decisions(choice, skill_results={owner: replay.skill_results})
    assert decision.get("skillOutcome") == expected
    assert PRIVATE not in str(decision)
    assert PRIVATE not in str(replay.skill_results)


@pytest.fixture
def transcript() -> Transcript:
    conversation, user, org, tenant = (uuid4() for _ in range(4))
    common = {"conversation_id": conversation, "user_id": user, "org_id": org, "tenant_id": tenant}
    parent = ConversationRun(id=uuid4(), source="chat", status="interrupted", **common)
    resumed = ConversationRun(
        id=uuid4(), parent_run_id=parent.id, source="resume", status="completed", **common
    )
    scene = Transcript(parent, resumed)
    scene.merged.subagents.append(
        {
            "subagentRunId": scene.child,
            "name": "worker",
            "status": "completed",
            "runId": SOURCE,
            "physicalRunId": str(parent.id),
        }
    )
    return scene


def test_masked_approval_matches_its_private_proposal_without_publishing_it(
    transcript: Transcript,
) -> None:
    args = {"text": PRIVATE}
    call = transcript.issuer("proposal", args)
    action = transcript.ledger("approval", [(NAME, args, "reject")])
    function = transcript.merged.messages[0]["toolCalls"][0]["function"]
    function["arguments"] = ""
    assert not transcript.decisions(action)
    assert not transcript.decisions(
        action, evidence={transcript.resumed.id: {call: json.dumps(args)}}
    )
    assert not transcript.decisions(action, evidence={transcript.parent.id: {call: "{}"}})
    proof = {transcript.parent.id: {call: json.dumps(args)}}
    [decision] = transcript.decisions(action, evidence=proof)
    assert decision["decision"] == "reject" and decision["toolCallId"] == call
    assert PRIVATE not in repr(decision) and function["arguments"] == ""
    function["arguments"] = "{}"
    assert not transcript.decisions(action, evidence=proof)


def test_root_and_child_same_tool_and_original_args_receive_their_own_decision(
    transcript: Transcript,
) -> None:
    args = {"document": PRIVATE}
    root = transcript.issuer("root-issuer", args)
    child = transcript.issuer("child-issuer", args, owner=transcript.child)
    consumed_root = transcript.ledger("root-interrupt", [(NAME, args, "approve")])
    consumed_child = transcript.ledger("child-interrupt", [(NAME, args, "reject")], child=True)
    result = transcript.decisions(consumed_child, consumed_root)
    rows = {row["interruptId"]: row for row in result}
    assert rows == {
        "root-interrupt": {
            "messageId": "root-issuer",
            "toolCallId": root,
            "physicalRunId": str(transcript.parent.id),
            "interruptId": "root-interrupt",
            "actionIndex": 0,
            "decision": "approve",
        },
        "child-interrupt": {
            "messageId": "child-issuer",
            "toolCallId": child,
            "physicalRunId": str(transcript.parent.id),
            "interruptId": "child-interrupt",
            "actionIndex": 0,
            "decision": "reject",
            "subagentRunId": transcript.child,
        },
    }
    serialized = json.dumps(rows)
    assert PRIVATE not in serialized
    assert "provider-private-id" not in serialized
    assert consumed_root.args_digest not in serialized


def test_same_name_actions_use_original_argument_digests_and_persisted_action_order(
    transcript: Transcript,
) -> None:
    one, two = {"value": "first-original"}, {"value": "second-original"}
    second_id = transcript.issuer("second", two, raw="call-b")
    first_id = transcript.issuer("first", one, raw="call-a")
    decided = transcript.ledger("two-actions", [(NAME, one, "edit"), (NAME, two, "reject")])
    result = sorted(transcript.decisions(decided), key=lambda row: row["actionIndex"])
    assert [(row["toolCallId"], row["actionIndex"], row["decision"]) for row in result] == [
        (first_id, 0, "edit"),
        (second_id, 1, "reject"),
    ]


def test_identical_parallel_candidates_are_ambiguous_even_with_one_tool_name_and_digest(
    transcript: Transcript,
) -> None:
    original = {"value": "same"}
    transcript.issuer("parallel-a", original, raw="a")
    transcript.issuer("parallel-b", original, raw="b")
    consumed = transcript.ledger("ambiguous", [(NAME, original, "approve")])
    assert transcript.decisions(consumed) == []


@pytest.mark.parametrize(
    "mismatch",
    [
        "wrong-public-binding",
        "wrong-raw-id",
        "wrong-physical-binding",
        "missing-source",
        "other-branch",
        "wrong-continuation-parent",
        "missing-owner",
        "other-owner",
        "not-assistant",
        "proposal-digest",
    ],
)
def test_mismatched_ownership_or_proposal_never_attaches_a_decision(
    transcript: Transcript, mismatch: str
) -> None:
    args = {"value": PRIVATE}
    transcript.issuer("issuer", args)
    consumed = transcript.ledger("interrupt", [(NAME, args, "approve")])
    link = transcript.merged.message_links[0]
    if mismatch == "wrong-public-binding":
        link.run_id = "another-public-run"
    elif mismatch == "wrong-raw-id":
        transcript.continuations[0] = replace(
            transcript.continuations[0], raw_id="another-raw-call"
        )
    elif mismatch == "wrong-physical-binding":
        link.physical_run_id = str(transcript.resumed.id)
    elif mismatch == "missing-source":
        consumed = replace(consumed, source_run_ids=(uuid4(),))
    elif mismatch == "other-branch":
        transcript.resumed.parent_run_id = uuid4()
    elif mismatch == "wrong-continuation-parent":
        transcript.continuations[0] = replace(
            transcript.continuations[0], parent_message_id="different-issuer"
        )
    elif mismatch == "missing-owner":
        transcript.owners.clear()
    elif mismatch == "other-owner":
        transcript.owners["interrupt"] = transcript.child
    elif mismatch == "not-assistant":
        transcript.merged.messages[0]["role"] = "user"
    elif mismatch == "proposal-digest":
        consumed = replace(consumed, args_digest=digest([[NAME, {"value": "different proposal"}]]))
    proofs: dict[str, ApprovalIssuance] = {}
    assert transcript.decisions(consumed, issuances=proofs) == []
    assert not proofs


def test_revoked_child_and_sibling_namespace_do_not_authorize_historical_decision(
    transcript: Transcript,
) -> None:
    args = {"query": PRIVATE}
    transcript.issuer("agent", args, owner=transcript.child)
    consumed = transcript.ledger("child", [(NAME, args, "edit")], child=True)
    assert transcript.decisions(consumed, revoked=True) == []
    assert transcript.decisions(replace(consumed, namespace=("tools:sibling",))) == []


def test_incomplete_multi_action_proof_cannot_restore_just_the_first_action(
    transcript: Transcript,
) -> None:
    one, two = {"v": "first"}, {"v": "second"}
    transcript.issuer("item-one", one)
    consumed = transcript.ledger("two-required", [(NAME, one, "approve"), (NAME, two, "reject")])
    assert transcript.decisions(consumed) == []


def test_conflicting_history_or_multiple_claims_cannot_assign_two_decisions_to_one_call(
    transcript: Transcript,
) -> None:
    args = {"v": PRIVATE}
    transcript.issuer("only", args)
    original = transcript.ledger("interrupt", [(NAME, args, "approve")])
    conflicting = replace(original, actions=(replace(original.actions[0], decision="edit"),))
    assert transcript.decisions(original, conflicting) == []
    assert len(transcript.decisions(original, original)) == 1
    transcript.continuations[0] = replace(
        transcript.continuations[0], raw_id="conflicting-private-issuance"
    )
    assert transcript.decisions(original) == []


def test_only_a_consistently_typed_observed_approval_can_supply_a_root_or_child_actor() -> None:
    from app.agent_runtime.ag_ui_v1 import public_subagent_id
    from app.agent_runtime.protocol_events import stored_protocol_event
    from app.services.ag_ui_journal import JournalEntry, JournalPage
    from app.services.ag_ui_snapshot_journal import SnapshotRunReplay, _ObservedOwners

    namespace = ("tools:delegated",)
    child = public_subagent_id("thread", namespace)
    approval = {"action_requests": [{"name": "search", "args": {}}], "review_configs": []}
    question = {"type": "ask_user", "question": "Which entry?"}
    sources = [
        ("root", (), approval),
        ("child", namespace, approval),
        ("child", (), approval),
        ("question", (), question),
        ("conflict", (), approval),
        ("conflict", (), question),
        ("revoked-child", ("tools:hidden",), approval),
        ("revoked-child", (), approval),
    ]
    observed = _ObservedOwners()
    for seq, (slot, ns, value) in enumerate(sources, start=1):
        event = stored_protocol_event(
            run_id="physical",
            thread_id="thread",
            seq=seq,
            method="input.requested",
            namespace=list(ns),
            data={"interrupt_id": slot, "payload": value},
        )
        observed.observe(
            JournalPage("g", (JournalEntry(seq, str(seq), (event,)),), False, False, "interrupted")
        )
    replay = SnapshotRunReplay(
        visibility=ChildVisibility(False, frozenset(), frozenset({namespace})),
        subagents=[{"subagentRunId": child}],
    )
    observed.bind(replay, "thread", {})
    assert replay.approval_interrupt_owners == {"root": None, "child": child}


@pytest.mark.parametrize(
    "case",
    [
        "approved",
        "edited",
        "rejected",
        "other_run",
        "two_resumes",
        "other_public_run",
        "other_thread",
        "other_tenant",
        "other_user",
        "other_org",
        "unverified",
        "unfinished",
        "other_message",
        "other_parent",
        "other_call",
        "old",
        "private",
        "shared",
    ],
)
async def test_protected_write_notice_requires_the_proved_approval_and_resumed_result(
    transcript: Transcript, case: str
) -> None:
    args = {"text": PRIVATE}
    call = transcript.issuer("ask", args, name="apply", raw="original")
    mode: Literal["approve", "edit", "reject"] = (
        "reject" if case == "rejected" else "edit" if case == "edited" else "approve"
    )
    choice = transcript.ledger("approval", [("apply", args, mode)])
    if case == "other_thread":
        transcript.resumed.conversation_id = uuid4()
    if case == "other_tenant":
        transcript.resumed.tenant_id = uuid4()
    if case == "other_user":
        transcript.resumed.user_id = uuid4()
    if case == "other_org":
        transcript.resumed.org_id = uuid4()
    proofs: dict[str, ApprovalIssuance] = {}
    if case == "two_resumes":
        sibling = ConversationRun(
            id=uuid4(),
            parent_run_id=transcript.parent.id,
            source="resume",
            status="completed",
            tenant_id=transcript.parent.tenant_id,
            org_id=transcript.parent.org_id,
            user_id=transcript.parent.user_id,
            conversation_id=transcript.parent.conversation_id,
        )
        decisions = transcript.decisions(
            choice, replace(choice, resumed_run_id=sibling.id), sibling=sibling, issuances=proofs
        )
        assert proofs[call].resumed_run is None
    else:
        decisions = transcript.decisions(choice, issuances=proofs)
    assert decisions
    notice = "요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요."
    mid = ag_ui_v1_issuance.public_tool_result_id(call)
    row: Row = {
        "id": "other" if case == "other_message" else mid,
        "role": "tool",
        "toolCallId": call,
        "content": PRIVATE if case == "private" else notice,
    }
    if case != "old":
        row["metadata"] = {"moldy": {"isError": True, "writeFailure": "timeout", "raw": PRIVATE}}
    resumed = str(transcript.resumed.id)
    run = str(uuid4()) if case == "other_run" else resumed
    verified = {transcript.thread, str(transcript.parent.id)}
    if case != "unverified":
        verified.update({run, resumed})
    snapshot = AgUiSnapshot.model_validate(
        {
            "thread_id": transcript.thread,
            "messages": [*transcript.merged.messages, row],
            "message_links": [
                *transcript.merged.message_links,
                {
                    "message_id": row["id"],
                    "physical_run_id": run,
                    "run_id": "another" if case == "other_public_run" else RESUME,
                    "parent_message_id": "other" if case == "other_parent" else "ask",
                    "parent_tool_call_id": "other" if case == "other_call" else None,
                },
            ],
            "approval_decisions": decisions,
        }
    )
    assert transcript.parent.tenant_id
    projected = await protect_snapshot(
        snapshot,
        GatePolicy(
            transcript.parent.tenant_id, "enforce", surface=None if case == "shared" else "web_chat"
        ),
        verified_server_ids=verified,
        unfinished_run_ids={resumed} if case == "unfinished" else (),
        approval_issuances=proofs,
    )
    results = [row for row in projected.messages if row.role == "tool"]
    if case in {"approved", "edited"}:
        (result,) = results
        assert result.content == notice
        assert result.metadata == {"moldy": {"isError": True, "writeFailure": "timeout"}}
        (link,) = [entry for entry in projected.message_links if entry.message_id == mid]
        assert link.parent_tool_call_id == call and link.parent_message_id == "ask"
        assert link.physical_run_id == resumed and link.run_id == RESUME
    else:
        assert not results
    assert PRIVATE not in projected.model_dump_json()


@pytest.mark.parametrize("parentless", [False, True])
async def test_only_the_matched_approval_can_disambiguate_a_public_id(
    transcript: Transcript, parentless: bool
) -> None:
    args = {"text": PRIVATE}
    call = transcript.issuer("proposal", args, raw="note-bzda")
    if parentless:
        call = ag_ui_v1_issuance.public_tool_call_id(SOURCE, None, None, "note-ekea")
        row = transcript.merged.messages[0]
        row["id"] = call
        row["toolCalls"][0]["id"] = call
        transcript.merged.message_links[0].message_id = call
        transcript.continuations[0] = replace(
            transcript.continuations[0],
            parent_message_id=None,
            source_message_id=None,
            public_id=call,
            raw_id="note-ekea",
        )
    consumed = transcript.ledger("approval", [(NAME, args, "approve")])
    proofs: dict[str, ApprovalIssuance] = {}
    decisions = transcript.decisions(consumed, issuances=proofs)
    assert len(decisions) == 1 and set(proofs) == {call}
    snap = AgUiSnapshot.model_validate(
        {
            "thread_id": transcript.thread,
            "messages": transcript.merged.messages,
            "message_links": transcript.merged.message_links,
            "approval_decisions": decisions,
        }
    )
    assert transcript.parent.tenant_id
    policy = GatePolicy(transcript.parent.tenant_id, "enforce", surface="web_chat")
    verified = {transcript.thread, str(transcript.parent.id)}

    async def read(
        snapshot: AgUiSnapshot = snap,
        current: GatePolicy = policy,
        ids: set[str] = verified,
        evidence: dict[str, ApprovalIssuance] = proofs,
    ) -> AgUiSnapshot:
        return await protect_snapshot(
            snapshot, current, verified_server_ids=ids, approval_issuances=evidence
        )

    result = await read()
    assert result.approval_decisions == snap.approval_decisions
    assert PRIVATE not in result.model_dump_json()
    assert call in result.model_dump_json()
    with pytest.raises(GateRejected):
        await checked_tool_block(policy, {"type": "tool_call", "id": call, "name": NAME})
    with pytest.raises(GateRejected):
        await read(evidence={})
    stale = proofs.copy()
    transcript.owners.clear()
    assert transcript.decisions(consumed, issuances=stale) == []
    assert not stale
    with pytest.raises(GateRejected):
        await read(evidence=stale)
    for missing in verified:
        with pytest.raises(GateRejected):
            await read(ids=verified - {missing})
    for other in (
        replace(policy, tenant_id=uuid4()),
        replace(policy, action="block"),
        replace(policy, entity_actions=(("BUSINESS_REG", "block"),)),
        replace(policy, entity_actions=(("BUSINESS_REG", "redact"),)),
        replace(policy, minimums=(CompanyMinimum("egress", ("kr",), ("BUSINESS_REG",), "redact"),)),
        replace(policy, minimums=(CompanyMinimum("egress", ("kr",), ("BUSINESS_REG",), "block"),)),
    ):
        with pytest.raises(GateRejected) as denial:
            await read(current=other)
        assert denial.value.reason == GateReason.POLICY_BLOCKED
    with pytest.raises(GateRejected):
        await protect_snapshot(
            snap,
            policy,
            verified_server_ids=verified,
            approval_issuances=proofs,
            secret_values={call},
        )
    for changes in (
        {"message_id": "unrelated"},
        {"physical_run_id": str(uuid4())},
        {"action_index": 1},
        {"decision": "reject"},
        {"interrupt_id": "other"},
        {"tool_call_id": call[:-1] + ("a" if call[-1] != "a" else "b")},
    ):
        altered = snap.model_copy(deep=True)
        altered.approval_decisions[0] = altered.approval_decisions[0].model_copy(update=changes)
        with pytest.raises(GateRejected):
            await read(altered)
    for mismatch in (
        "thread",
        "public",
        "physical",
        "missing",
        "duplicate",
        "different-tool",
        "duplicate-link",
    ):
        altered = snap.model_copy(deep=True)
        if mismatch == "thread":
            altered.thread_id = str(uuid4())
        elif mismatch == "public":
            altered.message_links[0].run_id = "other"
        elif mismatch == "physical":
            altered.message_links[0].physical_run_id = str(uuid4())
        elif mismatch == "missing":
            altered.messages.clear()
        elif mismatch == "duplicate":
            altered.approval_decisions *= 2
        elif mismatch == "different-tool":
            from ag_ui.core import AssistantMessage

            issuer = altered.messages[0]
            assert isinstance(issuer, AssistantMessage) and issuer.tool_calls
            issuer.tool_calls[0].function.name = "other"
        else:
            altered.message_links *= 2
        with pytest.raises(GateRejected):
            await read(altered)


@pytest.mark.parametrize(
    ("raw", "entity"),
    [
        ("note-ecaa", "CORP_REG"),
        ("note-gcaa", "CARD"),
        ("note-ifaa", "RRN"),
        ("note-siaa", "PHONE"),
        ("note-pvaa", "PNU"),
        ("note-ktfa", "FRN"),
        ("note-ldka", "PHONE"),
    ],
)
async def test_numeric_collisions_are_only_disambiguated_for_bound_issuances(
    transcript: Transcript, raw: str, entity: str
) -> None:
    from app.guardrails.detectors import detect

    args = {"text": PRIVATE}
    call = transcript.issuer("proposal", args, raw=raw)
    assert entity in [f.entity for f in detect(call, ["common", "kr"])]
    proof: dict[str, ApprovalIssuance] = {}
    consumed = transcript.ledger("approval", [(NAME, args, "approve")])
    decisions = transcript.decisions(consumed, issuances=proof)
    snapshot = AgUiSnapshot.model_validate(
        {
            "thread_id": transcript.thread,
            "messages": transcript.merged.messages,
            "message_links": transcript.merged.message_links,
            "approval_decisions": decisions,
        }
    )
    assert transcript.parent.tenant_id
    policy = GatePolicy(transcript.parent.tenant_id, "enforce", surface="web_chat")
    ids = {transcript.thread, str(transcript.parent.id)}
    with pytest.raises(GateRejected):
        await protect_snapshot(snapshot, policy, verified_server_ids=ids)
    with pytest.raises(GateRejected):
        await checked_tool_block(policy, {"type": "tool_call", "id": call, "name": NAME})
    with pytest.raises(GateRejected):
        await protect_snapshot(
            snapshot,
            replace(policy, entity_actions=((entity, "block"),)),
            verified_server_ids=ids,
            approval_issuances=proof,
        )
    result = await protect_snapshot(
        snapshot, policy, verified_server_ids=ids, approval_issuances=proof
    )
    assert result.approval_decisions[0].tool_call_id == call
