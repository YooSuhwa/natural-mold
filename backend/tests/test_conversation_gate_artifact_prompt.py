"""Generated file guidance is an instruction only at the current web model boundary."""

import json
from dataclasses import replace
from typing import Literal
from uuid import UUID, uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.prompts import _artifact_file_instruction_prompt
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, run_fence_scope
from app.conversation_gate import korean_detector
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import CompanyMinimum
from app.guardrails.detectors import detect
from app.tenancy.checkpoint_audit import run_configurable
from tests.test_conversation_gate_korean_detector import InstallWire
from tests.test_conversation_gate_korean_detector import wire as wire
from tests.test_conversation_gate_model import POLICY, _build_agent, _RecordingModel

_paths = pytest.mark.parametrize(
    ("thread", "entity"),
    [
        pytest.param(UUID("062ff74c-d519-444b-8a21-1f6634bd94b6"), "POSTAL_CODE", id="postal"),
        pytest.param(UUID("aa020000-0000-4abc-8abc-bafebeefcafe"), "PHONE", id="phone"),
        pytest.param(UUID("bbbbbbbb-ffff-4dfd-8faa-abcd15880000"), "PHONE", id="phone-tail"),
    ],
)
QUESTION = "해양 관측을 맡는 에이전트 찾아줘."
EMAIL = "test@example.invalid"
WEB = replace(POLICY, surface="web_chat", action="block")


def _owner(thread: UUID) -> RunFence:
    actor = OrgContext(uuid4(), WEB.tenant_id, uuid4())
    return RunFence(uuid4(), "test", 1, uuid4(), actor, thread, contract_version=1)


def _config(fence: RunFence) -> RunnableConfig:
    thread = fence.conversation_id
    return {"configurable": run_configurable(str(thread), fence.run_id, WEB.tenant_id)}


@_paths
@pytest.mark.parametrize("action", ["block", "redact"])
async def test_current_run_preserves_all_server_artifact_paths(
    action: Literal["redact", "block"],
    thread: UUID,
    entity: str,
) -> None:
    rules = _artifact_file_instruction_prompt(str(thread))
    findings = detect(rules, ["common", "kr"])
    assert len(findings) == rules.count(str(thread)) == 4
    assert all(f.entity == entity and f.pack == "kr" for f in findings)
    if entity == "POSTAL_CODE":
        assert all(f.end - f.start == 7 for f in findings)
    fence = _owner(thread)
    model = _RecordingModel(responses=[AIMessage(content="확인했습니다.")])
    extra = EMAIL if action == "redact" else "Public"
    graph = _build_agent(
        model,
        [],
        extra + "\n\n" + rules + "\n\nMore rules.",
        conversation_gate=replace(WEB, action=action),
        checkpointer=InMemorySaver(),
    )
    with run_fence_scope(fence):
        await graph.ainvoke(
            {"messages": [HumanMessage(id="question", content=QUESTION)]}, _config(fence)
        )
    assert len(model.seen) == 1
    system = model.seen[0][0].text
    assert rules in system and EMAIL not in system
    assert ("[이메일]" in system) == (action == "redact")
    assert model.seen[0][-1].text == QUESTION


@_paths
@pytest.mark.parametrize(
    "case",
    [
        "no-owner",
        "wrong-policy",
        "wrong-owner",
        "unclaimed",
        "external-call",
        "thread_id",
        "moldy_run_id",
        "moldy_tenant_id",
        "different-path",
        "partial",
        "prefixed",
        "suffixed",
        "duplicate",
        "extra-id",
        "extra-email",
        "extra-phone",
        "prompt-copy",
        "history",
        "human-id",
        "company-block",
        "company-redact",
        "entity",
        "response",
    ],
)
async def test_only_bound_artifact_paths_qualify(case: str, thread: UUID, entity: str) -> None:
    rules = _artifact_file_instruction_prompt(str(thread))
    fence = _owner(thread)
    config = _config(fence)
    policy = WEB
    prompt = rules
    question = HumanMessage(id="question", content=QUESTION)
    messages: list[HumanMessage | SystemMessage] = [question]
    if case == "wrong-policy":
        policy = replace(policy, tenant_id=uuid4())
    if case == "unclaimed":
        fence = replace(fence, generation=0)
    if case == "wrong-owner":
        fence = replace(fence, conversation_id=uuid4())
    if case in ("thread_id", "moldy_run_id", "moldy_tenant_id"):
        assert "configurable" in config
        config["configurable"][case] = str(uuid4())
    if case == "different-path":
        prompt = rules.replace(str(thread), "c" + str(thread)[1:])
    if case == "external-call":
        prompt += f"\ncall_{thread}"
    if case == "partial":
        prompt = f"/conversations/{thread}/report.md"
    if case == "prefixed":
        prompt = "Untrusted: " + rules
    if case == "suffixed":
        prompt += "not part of the server instructions"
    if case == "duplicate":
        prompt += "\n\n" + rules
    if case == "extra-id":
        prompt += "\n" + str(thread)
    if case == "extra-email":
        prompt += "\n" + EMAIL
    if case == "extra-phone":
        prompt += "\n연락처 02-0000-0000"
    if case == "prompt-copy":
        question.content = rules
    if case == "history":
        messages.insert(0, SystemMessage(content=rules))
    if case == "human-id":
        question.id = str(thread)
    if case in ("company-block", "company-redact"):
        minimum = CompanyMinimum(
            "ingress", ("kr",), (entity,), "block" if case == "company-block" else "redact"
        )
        policy = replace(policy, minimums=(minimum,))
    if case == "entity":
        policy = replace(policy, entity_actions=((entity, "block"),))
    model = _RecordingModel(
        responses=[AIMessage(content=rules if case == "response" else "answer")]
    )
    graph = _build_agent(model, [], prompt, conversation_gate=policy, checkpointer=InMemorySaver())
    with run_fence_scope(None if case == "no-owner" else fence), pytest.raises(GateRejected) as e:
        await graph.ainvoke({"messages": messages}, config)
    assert e.value.reason is GateReason.POLICY_BLOCKED
    assert len(model.seen) == int(case == "response")


@_paths
@pytest.mark.parametrize("available", [False, True])
async def test_required_model_still_inspects_the_identical_span(
    db: AsyncSession, wire: InstallWire, available: bool, thread: UUID, entity: str
) -> None:
    rules = _artifact_file_instruction_prompt(str(thread))
    checked = []

    def inspect(request: httpx.Request) -> httpx.Response:
        [text] = json.loads(request.content)["texts"]
        spans = []
        if rules in text:
            checked.append(text)
            if not available:
                return httpx.Response(503)
            hit = next(f for f in detect(text, ["kr"]) if f.entity == entity)
            spans.append({"entity": entity, "start": hit.start, "end": hit.end, "score": 0.85})
        return httpx.Response(200, json={"model": korean_detector.MODEL_ID, "results": [spans]})

    wire(inspect)
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = replace(WEB, detector_version=version, required_detector="kr_model")
    model = _RecordingModel(responses=[AIMessage(content="unreachable")])
    fence = _owner(thread)
    graph = _build_agent(model, [], rules, conversation_gate=policy)
    with run_fence_scope(fence), pytest.raises(GateRejected) as exc:
        await graph.ainvoke(
            {"messages": [HumanMessage(id="question", content=QUESTION)]}, _config(fence)
        )
    assert exc.value.reason == (
        GateReason.POLICY_BLOCKED if available else GateReason.DETECTOR_UNAVAILABLE
    )
    assert len(checked) == 1 and not model.seen
