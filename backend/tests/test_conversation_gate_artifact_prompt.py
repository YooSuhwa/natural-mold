"""Generated file guidance is an instruction only at the current web model boundary."""

import json
from dataclasses import replace
from typing import Literal
from uuid import UUID, uuid4

import httpx
import pytest
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.instructions import run_instructions
from app.agent_runtime.runtime.prompts import _artifact_file_instruction_prompt
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, run_fence_scope
from app.conversation_gate import korean_detector
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.ingress import inspect_model_system
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.model_middleware import PLACEHOLDER_GUIDANCE
from app.conversation_gate.policy import CompanyMinimum, Direction, GatePolicy
from app.guardrails.actions import label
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
_wordings = pytest.mark.parametrize("wording", ["before the update", "now"])
QUESTION = "해양 관측을 맡는 에이전트 찾아줘."
EMAIL = "test@example.invalid"
WEB = replace(POLICY, surface="web_chat", action="block")


def _rules(wording: str, thread: UUID) -> str:
    if wording != "now":
        return _artifact_file_instruction_prompt(str(thread))
    return run_instructions(
        "관측 자료를 정리합니다.",
        thread_id=str(thread),
        files=True,
        skills=[{"slug": "tide", "name": "tide", "description": "Tide tables"}],
        skills_folder=f"/runtime/{thread}/agents/agent_15880000/skills/",
    )


def _owner(thread: UUID) -> RunFence:
    actor = OrgContext(uuid4(), WEB.tenant_id, uuid4())
    helpers = (("root/agent_15880000", uuid4()),)
    return RunFence(
        uuid4(), "test", 1, uuid4(), actor, thread, contract_version=1, child_paths=helpers
    )


def _config(fence: RunFence) -> RunnableConfig:
    thread = fence.conversation_id
    return {"configurable": run_configurable(str(thread), fence.run_id, WEB.tenant_id)}


@_paths
@_wordings
@pytest.mark.parametrize("action", ["block", "redact"])
async def test_current_run_preserves_all_server_artifact_paths(
    action: Literal["redact", "block"], wording: str, thread: UUID, entity: str
) -> None:
    rules = _rules(wording, thread)
    findings = detect(rules, ["common", "kr"])
    paths = [f for f in findings if rules[f.start : f.end] != "15880000" or entity == "PHONE"]
    assert len(findings) == rules.count(str(thread)) + (wording == "now")
    assert paths and all(f.entity == entity and f.pack == "kr" for f in paths)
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
    assert rules in system.replace(f"\n\n{PLACEHOLDER_GUIDANCE}", "") and EMAIL not in system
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
@_wordings
async def test_only_bound_artifact_paths_qualify(
    wording: str, case: str, thread: UUID, entity: str
) -> None:
    rules = _rules(wording, thread)
    other = "c" + str(thread)[1:]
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
        prompt = rules.replace(str(thread), other)
    if case == "external-call":
        prompt += f"\ncall_{thread}"
    if case == "partial":
        prompt = f"/conversations/{thread}/report.md"
    if case == "prefixed":
        prompt = rules.replace("- 대화 폴더", "- 다른 대화 폴더")
        if wording != "now":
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
        responses=[AIMessage(rules.replace(str(thread), other) if case == "response" else "답")]
    )
    graph = _build_agent(model, [], prompt, conversation_gate=policy, checkpointer=InMemorySaver())
    with run_fence_scope(None if case == "no-owner" else fence), pytest.raises(GateRejected) as e:
        await graph.ainvoke({"messages": messages}, config)
    assert e.value.reason is GateReason.POLICY_BLOCKED
    assert len(model.seen) == int(case == "response")


def _worked(thread: str) -> list[BaseMessage]:
    """A turn that saves a picture in the folder of ``thread`` and shows it."""
    saved = {"name": "save", "args": {"path": f"/conversations/{thread}/a.png"}, "id": "call-save"}
    shown = f"![image](/api/conversations/{thread}/files/a.png)"
    return [
        AIMessage("", id="calls", tool_calls=[saved]),
        ToolMessage(shown, id="saved", tool_call_id="call-save", name="save"),
        AIMessage(shown, id="answer"),
    ]


@_paths
@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize("action", ["block", "redact"])
async def test_the_chats_own_files_pass_in_its_calls_results_and_answers(
    action: Literal["redact", "block"], direction: Direction, thread: UUID, entity: str
) -> None:
    policy = replace(WEB, action=action)
    with run_fence_scope(_owner(thread)):
        for message in _worked(str(thread)):
            safe = await safe_history_message(policy, message, direction=direction)
            assert (safe.content, getattr(safe, "tool_calls", None)) == (
                message.content,
                getattr(message, "tool_calls", None),
            )
        for message in _worked("c" + str(thread)[1:]):
            if action == "block":
                with pytest.raises(GateRejected):
                    await safe_history_message(policy, message, direction=direction)
            else:
                safe = await safe_history_message(policy, message, direction=direction)
                assert label(entity) in str(safe)


@pytest.mark.parametrize("written", ["system", "call", "answer"])
async def test_only_the_folder_of_a_helper_of_this_run_passes(written: str) -> None:
    """The ID of any other agent there is a number that somebody wrote."""
    thread = UUID("abcdefab-abcd-4abc-8abc-abcdefabcdef")

    async def checked(number: str) -> str:
        rules = _rules("now", thread).replace("15880000", number)
        path = f"/runtime/{thread}/agents/agent_{number}/skills/tide/SKILL.md"
        if written == "system":
            return await inspect_model_system(policy, rules, direction="ingress")
        call = {"name": "read_file", "args": {"file_path": path}, "id": "call-read"}
        message = AIMessage("", tool_calls=[call]) if written == "call" else AIMessage(path)
        return str(await safe_history_message(policy, message, direction="ingress"))

    policy = replace(WEB, action="redact")
    with run_fence_scope(_owner(thread)):
        helper, other = await checked("15880000"), await checked("15881111")
    assert "agent_15880000/skills/" in helper and label("PHONE") not in helper
    assert f"agent_[{label('PHONE')}]/skills/" in other and "15881111" not in other
    policy = WEB
    with run_fence_scope(_owner(thread)):
        await checked("15880000")
        with pytest.raises(GateRejected):
            await checked("15881111")


@_paths
@pytest.mark.parametrize("written", ["question", "answer", "number", "glued"])
async def test_only_the_whole_id_of_the_shown_chat_passes(
    written: str, thread: UUID, entity: str
) -> None:
    """The screen and the exports are read without a run, so the policy names the chat."""
    path = f"/conversations/{thread}/a.png"
    text = {
        "question": path,
        "answer": path,
        "number": next(str(thread)[f.start : f.end] for f in detect(str(thread), ["kr"])),
        "glued": f"{thread}-{thread}",
    }[written]
    message = HumanMessage(text) if written == "question" else AIMessage(text)
    shown = replace(WEB, own_chat=thread)
    direction: Direction = "ingress" if written == "question" else "egress"
    assert shown == WEB and shown.version == WEB.version
    with pytest.raises(GateRejected):
        await safe_message(WEB, message, direction=direction)
    if written == "answer":
        assert (await safe_message(shown, message, direction=direction)).content == text
        return
    with pytest.raises(GateRejected):
        await safe_message(shown, message, direction=direction)


def test_a_saved_policy_names_no_chat() -> None:
    saved = replace(WEB, own_chat=uuid4()).to_snapshot()
    assert GatePolicy.from_snapshot(WEB.tenant_id, saved).own_chat is None
    with pytest.raises(GateRejected):
        GatePolicy.from_snapshot(WEB.tenant_id, {**saved, "own_chat": str(uuid4())})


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
