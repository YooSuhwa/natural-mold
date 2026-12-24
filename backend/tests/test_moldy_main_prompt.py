import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import Runnable
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.basic_tools import Basis, basic_tools_scope, build_basic
from app.agent_runtime.moldy_platform import PROMPT, proposal_tool, tool
from app.agent_runtime.moldy_proposals import PROMPT as PROPOSAL_PROMPT
from app.agent_runtime.prepared_run_input_builder import _STORED_SKILL_RULES
from app.agent_runtime.runtime.prompts import (
    _artifact_file_instruction_prompt,
    _interactive_tool_instruction_prompt,
    _system_prompt_with_temporal_context,
)
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS
from app.conversation_gate.policy import GatePolicy
from app.guardrails.detectors import Finding
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.seed.default_marketplace_skills import DOCUMENT_SKILL_SPECS
from app.services.conversation_stream_service import with_user_display_name_context
from app.services.moldy_platform import read
from app.skills.prompt import build_skills_prompt
from tests.conftest import override_get_current_user
from tests.test_conversation_gate_model import POLICY, _build_agent, _config, _RecordingModel
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

SYNTHETIC = UUID("bbbbbbbb-bbbb-4bbb-abbb-bbbbbbbbbbbb")
OFFICE = {"xlsx-spreadsheet", "docx-document", "pptx-presentation"}


async def assembled(db, main_run, mode, extra=""):
    active = await db.get_one(Conversation, UUID(main_run["conversation_id"]))
    agent = await db.get_one(Agent, active.agent_id)
    user = replace(await override_get_current_user(), display_name="ABC")
    base = with_user_display_name_context(agent.system_prompt, user)
    basis = Basis(SYNTHETIC, datetime(2026, 12, 19, tzinfo=UTC), "Asia/Seoul")
    metadata = {"basic_tools_v2": [str(basis.request), basis.accepted.isoformat(), basis.zone]}
    with basic_tools_scope(metadata):
        prompt = _system_prompt_with_temporal_context(base)
    prompt += "\n\n" + _artifact_file_instruction_prompt(str(SYNTHETIC))
    prompt += "\n\n" + _interactive_tool_instruction_prompt()
    if mode != "none":
        docs = [dict(s) for s in DOCUMENT_SKILL_SPECS if s["slug"] in OFFICE]
        assert len(docs) == 3
        docs[0]["description"] += extra
        prompt += _STORED_SKILL_RULES + "\n" + build_skills_prompt(docs)
    prompt += "\n\n" + PROMPT + "\n\n" + PROPOSAL_PROMPT
    tools = [
        tool(read),
        proposal_tool(read),
        *(
            build_basic(k, basis)
            for k in ["current_datetime", "resolve_relative_date", "calculator"]
        ),
    ]
    return prompt, tools


@pytest.mark.parametrize("mode", ["none", "office"])
@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("question", ["안녕하세요.", "담당자 소개를 보여 주세요."])
async def test_main_system_blocks_leave_public_guidance_intact(
    db, main_run, mode, action, question
):
    prompt, tools = await assembled(db, main_run, mode)
    model = _RecordingModel(
        profile={"max_input_tokens": 128000}, responses=[AIMessage(content="반갑습니다.")]
    )
    graph = _build_agent(
        model,
        tools,
        prompt,
        conversation_gate=replace(POLICY, surface="web_chat", action=action),
        checkpointer=InMemorySaver(),
    )
    await graph.ainvoke({"messages": [HumanMessage(id="greeting", content=question)]}, _config())
    assert len(model.seen) == 1
    assert model.seen[0][-1].text == question
    assert prompt in model.seen[0][0].text
    assert "[이름]" not in model.seen[0][0].text


async def _contact_graph(
    db: AsyncSession, main_run: dict[str, str], action: Literal["redact", "block"], extra: str
) -> tuple[Runnable, _RecordingModel, dict[str, list[HumanMessage]]]:
    prompt, tools = await assembled(db, main_run, "office", extra)
    model = _RecordingModel(
        profile={"max_input_tokens": 128000}, responses=[AIMessage(content="반갑습니다.")]
    )
    graph = _build_agent(
        model,
        tools,
        prompt,
        conversation_gate=replace(POLICY, surface="web_chat", action=action),
        checkpointer=InMemorySaver(),
    )
    state = {"messages": [HumanMessage(id="greeting", content="안녕하세요.")]}
    return graph, model, state


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("extra", [" 이름: 홍길동.", " sample@example.invalid"])
async def test_main_system_blocks_still_check_dynamic_names_and_contacts(
    db: AsyncSession,
    main_run: dict[str, str],
    action: Literal["redact", "block"],
    extra: str,
) -> None:
    graph, model, state = await _contact_graph(db, main_run, action, extra)
    if action == "block":
        with pytest.raises(GateRejected) as blocked:
            await graph.ainvoke(state, _config())
        assert blocked.value.reason is GateReason.POLICY_BLOCKED
        assert blocked.value.status == 422
        assert blocked.value.details == {"retryable": False}
        assert not model.seen
    else:
        await graph.ainvoke(state, _config())
        assert len(model.seen) == 1
        system = model.seen[0][0].text
        assert "홍길동" not in system and "sample@example.invalid" not in system
        assert system.count("[이름]") == int("홍길동" in extra)
        assert system.count("[이메일]") == int("@" in extra)


async def test_main_system_waiting_for_contact_scan_times_out_before_model(
    db: AsyncSession, main_run: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = "sample@example.invalid"
    graph, model, state = await _contact_graph(db, main_run, "block", f" {email}")
    assert INSPECTION_TIMEOUT_SECONDS == 2.0
    original = ingress._local_findings
    waiting = asyncio.Event()
    loop = asyncio.get_running_loop()
    clock = loop.time

    async def hold_contact_scan(policy: GatePolicy, text: str, packs: set[str]) -> list[Finding]:
        if email in text:
            waiting.set()
            monkeypatch.setattr(loop, "time", lambda: clock() + 30)
            await asyncio.Event().wait()
        return await original(policy, text, packs)

    monkeypatch.setattr(ingress, "_local_findings", hold_contact_scan)
    async with asyncio.timeout(10):
        with pytest.raises(GateRejected) as blocked:
            await graph.ainvoke(state, _config())
    assert waiting.is_set()
    assert blocked.value.reason is GateReason.TIMEOUT
    assert blocked.value.status == 503
    assert blocked.value.details == {"retryable": True}
    assert not model.seen


@pytest.mark.parametrize("late", [False, True])
async def test_main_proposes_only_on_first_protected_answer(db, main_run, client, late):
    from app.agent_runtime.moldy_platform import main_tools_scope
    from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
    from app.chat_recovery.fence import run_fence_scope
    from tests.test_moldy_proposals import TOOL, begin, finish
    from tests.test_moldy_sessions import HOME

    text = "공개 자료로 국내 전기차 수요를 심층 조사해 주세요."
    prompt, tools = await assembled(db, main_run, "office")
    run, fence = await begin(db, main_run, text)
    replies: list[BaseMessage] = [
        AIMessage(content="", tool_calls=[{"name": TOOL, "args": {"kind": "self"}, "id": "first"}]),
        AIMessage(content="아직 조사를 시작하지 않았습니다."),
    ]
    if late:
        replies.insert(
            0,
            AIMessage(
                content="",
                tool_calls=[{"name": "calculator", "args": {"expression": "1+1"}, "id": "initial"}],
            ),
        )
    model = _RecordingModel(profile={"max_input_tokens": 128000}, responses=replies)
    graph = _build_agent(
        model,
        tools,
        prompt,
        conversation_gate=replace(POLICY, surface="web_chat"),
        middleware=[RecoveryToolMiddleware()],
        checkpointer=InMemorySaver(),
    )
    with run_fence_scope(fence), main_tools_scope(fence, read):
        output = await graph.ainvoke(
            {"messages": [HumanMessage(id="deep", content=text)]}, _config()
        )
    assert len(model.seen) == len(replies)
    assert ("unavailable" if late else "confirmation_required") in output["messages"][-2].text
    await finish(db, run)
    item = (await client.get(HOME)).json().get("proposal")
    if late:
        assert not item
    else:
        assert item["kind"] == "self" and item["source"] == str(run.id)


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("read_only", [True, False])
async def test_private_access_instructions_do_not_trigger_the_contact_filter(
    db, main_run, action, read_only
):
    from app.agent_runtime.moldy_access import READ_RULE
    from app.agent_runtime.moldy_draft_tool import PROMPT as DRAFT_PROMPT

    base, _ = await assembled(db, main_run, "office")
    rules = base + "\n\n" + (READ_RULE if read_only else DRAFT_PROMPT)
    policy = replace(POLICY, surface="web_chat", action=action)
    for direction in ("ingress", "egress"):
        assert await ingress.inspect_model_system(policy, rules, direction=direction) == rules
