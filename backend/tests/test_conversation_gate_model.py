"""The real Deep Agents stack exposes only the protected ordinary chat surface."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.runtime_agent_builder import build_agent
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.guardrails.detectors import Finding
from app.guardrails.history import BLOCKED_RESULT, PLACEHOLDER
from app.guardrails.middleware import Guard
from app.guardrails.pseudonyms import Pseudonyms
from app.guardrails.rules import Rule, RuleSet
from app.schemas.conversation_graph_input import CHECKPOINT_BLOCK_MARKER, INBOX_INPUT_MARKER

EMAIL = "fixture.privacy@example.org"
POLICY = GatePolicy(uuid4(), "enforce", prohibit_original=True)


def _build_agent(*args: Any, conversation_gate: GatePolicy, **kwargs: Any) -> Any:
    with chat_model_build(conversation_gate):
        return build_agent(*args, **kwargs)


class _RecordingModel(FakeMessagesListChatModel):
    seen: list[list[BaseMessage]] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> _RecordingModel:
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


class _InjectedPrompt(AgentMiddleware):
    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        return await handler(
            request.override(system_message=SystemMessage(content=f"Memory: {EMAIL}"))
        )


def _config() -> RunnableConfig:
    return {"configurable": {"thread_id": str(uuid4())}}


@pytest.mark.parametrize("supplied", [False, True])
async def test_graph_issues_a_safe_id_only_when_the_provider_omits_one(
    supplied: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    issued = UUID("cdefabcd-fabc-4abc-bcad-abcdefabedca")
    provider_id = "provided-model-message" if supplied else None
    monkeypatch.setattr("app.conversation_gate.model_middleware.new_model_call_id", lambda: issued)
    model = _RecordingModel(responses=[AIMessage(content="answer", id=provider_id)])
    graph = _build_agent(model, [], "System", conversation_gate=POLICY)
    result = await graph.ainvoke(
        {"messages": [HumanMessage(id="question", content="prompt")]}, _config()
    )
    assert result["messages"][-1].id == (provider_id or f"lc_run--{issued}-0")


async def test_actual_graph_inspects_history_final_prompt_and_complete_provider_response() -> None:
    reply = AIMessage(
        content=[
            {"type": "text", "text": "Answer fixture.privacy@"},
            {"type": "text", "text": "example.org"},
        ],
        response_metadata={
            "request": EMAIL,
            "model_name": "safe-test-model",
            "moldy_guardrail_blocked_inputs": ["server-only"],
        },
        additional_kwargs={"provider_debug": EMAIL},
        usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
    )
    model = _RecordingModel(responses=[reply])
    graph = _build_agent(
        model,
        [],
        "System",
        middleware=[_InjectedPrompt()],
        checkpointer=InMemorySaver(),
        conversation_gate=POLICY,
    )
    config = _config()
    state = await graph.ainvoke(
        {"messages": [HumanMessage(id="question", content=f"Legacy input {EMAIL}")]}, config
    )
    assert len(model.seen) == 1
    assert "Memory:" in str(model.seen[0][0].content)
    assert EMAIL not in repr(model.seen)
    result = state["messages"][-1]
    assert isinstance(result, AIMessage)
    assert isinstance(result.content, str)
    assert result.content.startswith("Answer ") and EMAIL not in repr(result)
    assert result.usage_metadata == reply.usage_metadata
    assert result.response_metadata == {"model_name": "safe-test-model"}


async def test_actual_graph_rejects_unexpected_tool_call_without_side_effects() -> None:
    effects: list[str] = []

    @tool
    def deliver(text: str) -> str:
        """Deliver a message."""
        effects.append(text)
        return "ok"

    reply = AIMessage(
        content="", tool_calls=[{"name": "deliver", "args": {"text": EMAIL}, "id": "call1"}]
    )
    model = _RecordingModel(responses=[reply])
    graph = _build_agent(model, [deliver], "System", conversation_gate=POLICY)
    with pytest.raises(GateRejected) as exc:
        await graph.ainvoke({"messages": [HumanMessage(id="question", content="hello")]}, _config())
    assert exc.value.reason == GateReason.UNSUPPORTED_FIELD
    assert EMAIL not in str(exc.value)
    assert effects == []


async def test_recovery_and_inbox_authorship_survive_message_projection() -> None:
    marker = str(uuid4())
    meta = {"moldy_recovery_input_run": marker, INBOX_INPUT_MARKER: True}
    message = HumanMessage(id="input-1", content="safe", response_metadata=meta)
    safe = await safe_message(POLICY, message, direction="ingress")
    assert safe.response_metadata == meta
    message.response_metadata[CHECKPOINT_BLOCK_MARKER] = [["rule", "SECRET"]]
    with pytest.raises(GateRejected):
        await safe_message(POLICY, message, direction="ingress")


async def test_unsupported_media_and_required_detector_fail_before_provider_call() -> None:
    model = _RecordingModel(responses=[AIMessage(content="unreachable")])
    for policy, message, reason in [
        (
            POLICY,
            HumanMessage(id="question", content=[{"type": "image", "data": EMAIL}]),
            GateReason.UNSUPPORTED_FIELD,
        ),
        (
            GatePolicy(POLICY.tenant_id, "enforce", required_detector="kr_model"),
            HumanMessage(id="question", content="hello"),
            GateReason.DETECTOR_UNAVAILABLE,
        ),
    ]:
        graph = _build_agent(model, [], "System", conversation_gate=policy)
        with pytest.raises(GateRejected) as exc:
            await graph.ainvoke({"messages": [message]}, _config())
        assert exc.value.reason == reason
        assert not model.seen


@pytest.mark.parametrize("mode", ["off", "observe"])
async def test_non_enforcing_policy_preserves_tool_execution(mode: Any) -> None:
    calls: list[str] = []

    @tool
    def deliver(text: str) -> str:
        """Deliver the test message."""
        calls.append(text)
        return "ok"

    model = _RecordingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": "deliver", "args": {"text": "hello"}, "id": "call1"}],
            ),
            AIMessage(content="completed"),
        ]
    )
    graph = _build_agent(model, [deliver], "System", conversation_gate=GatePolicy(uuid4(), mode))
    result = await graph.ainvoke(
        {"messages": [HumanMessage(id="question", content="test")]}, _config()
    )
    assert calls == ["hello"]
    assert result["messages"][-1].content == "completed"


@pytest.mark.parametrize("stage", ["llm_send", "output"])
async def test_existing_stronger_agent_block_precedes_gate_redaction(stage: Any) -> None:
    guard = Guard(
        RuleSet(
            "test",
            1,
            (Rule("email", ("common",), frozenset([stage]), "block", frozenset(["EMAIL"])),),
        ),
        POLICY.tenant_id,
    )
    model = _RecordingModel(responses=[AIMessage(content=EMAIL)])
    graph = _build_agent(model, [], "System", guard=guard, conversation_gate=POLICY)
    prompt = EMAIL if stage == "llm_send" else "test"
    with pytest.raises(GateRejected) as exc:
        await graph.ainvoke({"messages": [HumanMessage(id="question", content=prompt)]}, _config())
    assert exc.value.reason == GateReason.POLICY_BLOCKED
    assert len(model.seen) == (1 if stage == "output" else 0)


async def test_incomplete_provider_usage_does_not_break_reply() -> None:
    msg = AIMessage(content="ok", response_metadata={"token_usage": {"prompt_tokens": 1}})
    result = await safe_message(POLICY, msg, direction="egress")
    assert isinstance(result, AIMessage)
    assert result.content == "ok"
    assert result.usage_metadata is None


async def test_original_free_turn_does_not_create_reversible_guardrail_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "Synthetic Name"

    async def detect(texts: list[str], packs: tuple[str, ...]) -> list[list[Finding]]:
        return [
            [Finding("PERSON", text.index(name), text.index(name) + len(name), 1.0, "kr_model")]
            if name in text
            else []
            for text in texts
        ]

    def forbidden_token(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("The protected text turn tried to mint a reversible pseudonym")

    monkeypatch.setattr("app.guardrails.middleware.detect_texts", detect)
    monkeypatch.setattr(Pseudonyms, "token_for", forbidden_token)
    guard = Guard(
        RuleSet(
            "test", 1, (Rule("people", ("kr_model",), frozenset(["llm_send"]), "pseudonymize"),)
        ),
        POLICY.tenant_id,
    )
    model = _RecordingModel(responses=[AIMessage(content="ok")])
    graph = _build_agent(model, [], "System", guard=guard, conversation_gate=POLICY)
    await graph.ainvoke({"messages": [HumanMessage(id="question", content=name)]}, _config())
    assert len(model.seen) == 1
    assert name not in repr(model.seen)
    assert guard.rules.rules[0].action == "pseudonymize"


async def test_historical_tool_projection_keeps_roles_and_refusals_and_omits_private_payloads() -> (
    None
):
    call = AIMessage(
        content=[
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "old-call", "input": {"contact": EMAIL}},
        ],
        tool_calls=[{"id": "old-call", "name": "lookup", "args": {"contact": EMAIL}}],
        additional_kwargs={"tool_calls": [{"function": {"arguments": EMAIL}}]},
    )
    safe = await safe_history_message(POLICY, call, direction="egress")
    assert isinstance(safe, AIMessage) and safe.content == "Checking."
    assert safe.tool_calls == [
        {"id": "old-call", "name": "lookup", "args": {}, "type": "tool_call"}
    ]
    assert EMAIL not in repr(safe)
    result = ToolMessage(
        content="A previously denied result",
        tool_call_id="old-call",
        name="lookup",
        artifact={"private": EMAIL},
        response_metadata={BLOCKED_RESULT: True},
    )
    checked = await safe_history_message(POLICY, result, direction="egress")
    assert isinstance(checked, ToolMessage) and checked.content == PLACEHOLDER
    assert checked.tool_call_id == "old-call" and checked.artifact is None
    with pytest.raises(GateRejected):
        await safe_message(POLICY, call, direction="egress")


@pytest.mark.parametrize("notes", [None, "Prefer short replies.", f"Contact {EMAIL}."])
async def test_company_email_block_checks_real_memory_and_accepts_clear_questions(
    tmp_path: Any, notes: str | None
) -> None:
    from deepagents.backends import FilesystemBackend

    if notes:
        (tmp_path / "AGENTS.md").write_text(notes)
    model = _RecordingModel(responses=[AIMessage(content="Good morning.", id="reply")])
    graph = _build_agent(
        model,
        [],
        "Reply briefly.",
        backend=FilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        memory=["/AGENTS.md"],
        conversation_gate=GatePolicy(
            uuid4(),
            "enforce",
            entity_actions=(("EMAIL", "block"), ("PERSON", "observe")),
            output_hold="complete",
        ),
    )
    prompt = {
        "messages": [HumanMessage(id="question", content="이름: 홍길동. 간단히 답해 주세요.")]
    }
    if notes and EMAIL in notes:
        with pytest.raises(GateRejected) as exc:
            await graph.ainvoke(prompt, _config())
        assert exc.value.reason == GateReason.POLICY_BLOCKED
        assert model.seen == []
    else:
        result = await graph.ainvoke(prompt, _config())
        assert result["messages"][-1].content == "Good morning."
        assert len(model.seen) == 1
        if notes:
            assert notes in str(model.seen[0][0].content)
