"""The real Deep Agents stack exposes only the protected ordinary chat surface."""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest
from langchain.tools import ToolRuntime
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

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
from app.tool_gateway.results import REFUSED, failure_message, refused

EMAIL = "fixture.privacy@example.org"
POLICY = GatePolicy(uuid4(), "enforce", prohibit_original=True)
_NUMERIC_UUID = UUID("02461859-1819-4fa7-8bae-ac7037e25b9e")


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


@pytest.mark.parametrize(("offered", "review"), [(True, False), (False, False), (True, True)])
async def test_protected_web_tool_round_trip(offered: bool, review: bool) -> None:
    from langgraph.types import Command, Overwrite

    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver

    invoked = []

    @tool
    def deliver(text: str) -> str:
        """Record the argument locally."""
        invoked.append(text)
        return "delivered result@example.org"

    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    name = "deliver" if offered else "other"
    model = _RecordingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": name, "id": "call1", "args": {"text": "send " + EMAIL}}],
            ),
            AIMessage(content="done"),
        ]
    )
    config = _config()
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        upstream, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(
        model,
        [deliver],
        "System",
        conversation_gate=policy,
        checkpointer=saver,
        interrupt_on={"deliver": True} if review else None,
        skills=["/skills/"] if review else None,
    )
    saver.bind_graph(graph)
    payload = {"messages": Overwrite([HumanMessage(id="fork-input", content="hello " + EMAIL)])}
    if not offered:
        with pytest.raises(GateRejected):
            await graph.ainvoke(payload, config, durability="sync")
        assert not invoked
        return
    state = await graph.ainvoke(payload, config, durability="sync")
    if review:
        [pending] = state["__interrupt__"]
        assert EMAIL not in repr(pending) and not invoked
        state = await graph.ainvoke(
            Command(resume={pending.id: {"decisions": [{"type": "approve"}]}}),
            config,
            durability="sync",
        )
    assert len(invoked) == 1 and invoked[0].startswith("send ") and EMAIL not in invoked[0]
    assert len(model.seen) == 2 and "delivered" in repr(model.seen[-1])
    assert state["messages"][-1].content == "done"
    checkpoints = [row async for row in upstream.alist(config)]
    assert checkpoints
    for protected in [
        model.seen,
        checkpoints,
        upstream.writes,
        upstream.blobs,
        state["messages"][1:],
    ]:
        assert EMAIL not in repr(protected) and "result@example.org" not in repr(protected)


async def test_web_attachment_content_and_name_are_masked_before_model_and_storage(
    tmp_path: Any,
) -> None:
    from PIL import Image

    from app.agent_runtime.attachment_inputs import (
        ATTACHMENT_REFS_KEY,
        AttachmentFile,
        AttachmentInputMiddleware,
        AttachmentInputs,
        attachment_ref,
    )
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver

    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    model = _RecordingModel(responses=[AIMessage(content="done")])
    config = _config()
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        upstream, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    path = tmp_path / "note.txt"
    path.write_text("public sample " + EMAIL)
    pic = tmp_path / "pic.png"
    Image.new("RGB", (5, 5)).save(pic)
    files = [
        AttachmentFile(str(uuid4()), EMAIL + ".txt", "text/plain", path),
        AttachmentFile(str(uuid4()), "pic.png", "image/png", pic),
    ]
    middleware = AttachmentInputMiddleware(AttachmentInputs({f.id: f for f in files}, True))
    refs = [
        attachment_ref(
            attachment_id=f.id,
            filename=f.filename,
            mime_type=f.mime_type,
            form="text" if f.path == path else "image",
        )
        for f in files
    ]
    graph = _build_agent(
        model, [], "System", middleware=[middleware], conversation_gate=policy, checkpointer=saver
    )
    saver.bind_graph(graph)
    message = HumanMessage(
        id="attachment-input", content="read", additional_kwargs={ATTACHMENT_REFS_KEY: refs}
    )
    state = await graph.ainvoke({"messages": [message]}, config, durability="sync")
    assert state["messages"][-1].content == "done"
    assert (
        len(model.seen) == 1
        and "public sample" in repr(model.seen[0])
        and "base64" in repr(model.seen[0])
    )
    assert EMAIL not in repr(model.seen)
    history = repr([upstream.writes, upstream.blobs, [row async for row in upstream.alist(config)]])
    assert EMAIL not in history and "base64" not in history and all(f.id in history for f in files)


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_an_image_reaches_every_model_call_of_a_protected_run(
    tmp_path: Any, action: Any
) -> None:
    from PIL import Image

    from app.agent_runtime.attachment_inputs import (
        ATTACHMENT_REFS_KEY,
        AttachmentFile,
        AttachmentInputMiddleware,
        AttachmentInputs,
        attachment_ref,
    )

    @tool
    async def look_up() -> str:
        """Look up a public fact."""
        return "public fact"

    path = tmp_path / "pic.png"
    Image.new("RGB", (5, 5)).save(path)
    file = AttachmentFile(str(uuid4()), "pic.png", "image/png", path)
    ref = attachment_ref(
        attachment_id=file.id, filename=file.filename, mime_type=file.mime_type, form="image"
    )
    model = _RecordingModel(
        responses=[
            AIMessage(content="", tool_calls=[{"name": "look_up", "id": "look-up", "args": {}}]),
            AIMessage(content="done"),
            AIMessage(content="again"),
        ]
    )
    graph = _build_agent(
        model,
        [look_up],
        "System",
        middleware=[AttachmentInputMiddleware(AttachmentInputs({file.id: file}, True))],
        conversation_gate=replace(POLICY, surface="web_chat", action=action),
        checkpointer=InMemorySaver(),
    )
    config = _config()
    first = HumanMessage(id="first", content="read", additional_kwargs={ATTACHMENT_REFS_KEY: [ref]})
    state = await graph.ainvoke({"messages": [first]}, config, durability="sync")
    assert state["messages"][-1].content == "done"
    follow = HumanMessage(id="follow", content="continue")
    state = await graph.ainvoke({"messages": [follow]}, config, durability="sync")
    assert state["messages"][-1].content == "again"
    assert model.seen
    for messages in model.seen:
        asked = next(m for m in messages if isinstance(m, HumanMessage))
        assert "image" in [block["type"] for block in asked.content if isinstance(block, dict)]


def _step(name: str, call_id: str, /, **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "id": call_id, "args": args}])


def _pdf_chat(tmp_path: Any, *, text_only_tools: bool) -> tuple[Any, HumanMessage, Any]:
    from unittest.mock import AsyncMock

    from app.agent_runtime.attachment_inputs import (
        ATTACHMENT_REFS_KEY,
        AttachmentFile,
        AttachmentInputMiddleware,
        AttachmentInputs,
        attachment_ref,
    )
    from tests.test_attachment_inputs import _pdf, _png

    data = _pdf("first page", "second page")
    path = tmp_path / "plan.pdf"
    path.write_bytes(data)
    file = AttachmentFile(
        str(uuid4()), "plan.pdf", "application/pdf", path, digest=hashlib.sha256(data).hexdigest()
    )
    ref = attachment_ref(
        attachment_id=file.id, filename=file.filename, mime_type=file.mime_type, form="pdf"
    )
    pixels = AsyncMock(return_value=base64.b64encode(_png()).decode())
    inputs = AttachmentInputs(
        {file.id: file},
        True,
        load=AsyncMock(return_value={file.id: file}),
        receipt=AsyncMock(),
        render=pixels,
        figure=pixels,
    )
    middleware = AttachmentInputMiddleware(
        inputs, context_window=64000, text_only_tools=text_only_tools
    )
    question = HumanMessage(
        id="question", content="read", additional_kwargs={ATTACHMENT_REFS_KEY: [ref]}
    )
    return middleware, question, pixels


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize(
    "look",
    [
        _step("render_page", "look", alias="doc1", page=2),
        _step("render_figure", "look", alias="doc1", number=1),
    ],
    ids=["page", "figure"],
)
async def test_a_page_picture_never_reaches_a_protected_model(
    tmp_path: Any, action: Any, look: AIMessage
) -> None:
    from app.agent_runtime.document_tools import TEXT_ONLY_VIEW

    middleware, question, pixels = _pdf_chat(tmp_path, text_only_tools=True)
    model = _RecordingModel(
        responses=[
            look,
            _step("read_document", "read", alias="doc1", first=2, last=2),
            AIMessage(content="done"),
        ]
    )
    graph = _build_agent(
        model,
        [],
        "System",
        middleware=[middleware],
        conversation_gate=replace(POLICY, surface="web_chat", action=action),
    )
    state = await graph.ainvoke({"messages": [question]}, _config())
    assert state["messages"][-1].content == "done"
    results = {m.tool_call_id: m.text for m in model.seen[-1] if isinstance(m, ToolMessage)}
    assert TEXT_ONLY_VIEW in results["look"]
    assert "second page" in results["read"]
    pixels.assert_not_awaited()
    assert "base64" not in repr(model.seen)


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("old_result", [False, True])
async def test_a_page_seen_before_protection_does_not_stop_the_next_question(
    tmp_path: Any, action: Any, old_result: bool
) -> None:
    saver = InMemorySaver()
    config = _config()
    before, question, pixels = _pdf_chat(tmp_path, text_only_tools=False)
    model = _RecordingModel(
        responses=[
            _step("render_page", "look", alias="doc1", page=2),
            AIMessage(content="seen"),
            AIMessage(content="done"),
        ]
    )
    policy = replace(POLICY, surface="web_chat", action=action)
    open_policy = replace(policy, mode="off", prohibit_original=False)
    graph = _build_agent(
        model, [], "System", middleware=[before], conversation_gate=open_policy, checkpointer=saver
    )
    state = await graph.ainvoke({"messages": [question]}, config, durability="sync")
    assert pixels.return_value in repr(model.seen)
    model.seen.clear()
    if old_result:
        seen = next(m for m in state["messages"] if isinstance(m, ToolMessage))
        name = f"document-result-{_NUMERIC_UUID.hex}"
        old = re.sub(r"document-result-\w+", name, str(seen.content))
        assert name in old
        seen = seen.model_copy(update={"content": old})
        await graph.aupdate_state(config, {"messages": [seen]}, as_node="model")

    after, _, _ = _pdf_chat(tmp_path, text_only_tools=True)
    graph = _build_agent(
        model, [], "System", middleware=[after], conversation_gate=policy, checkpointer=saver
    )
    follow = HumanMessage(id="follow", content="continue")
    state = await graph.ainvoke({"messages": [follow]}, config, durability="sync")
    assert state["messages"][-1].content == "done"
    assert model.seen and pixels.return_value not in repr(model.seen)


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_a_document_result_name_is_not_read_as_a_number(
    tmp_path: Any, action: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    middleware, question, _ = _pdf_chat(tmp_path, text_only_tools=True)
    monkeypatch.setattr("app.agent_runtime.document_tools.uuid.uuid4", lambda: _NUMERIC_UUID)
    model = _RecordingModel(
        responses=[
            _step("read_document", "read", alias="doc1", first=2, last=2),
            AIMessage(content="done"),
        ]
    )
    graph = _build_agent(
        model,
        [],
        "System",
        middleware=[middleware],
        conversation_gate=replace(POLICY, surface="web_chat", action=action),
    )
    state = await graph.ainvoke({"messages": [question]}, _config())
    assert state["messages"][-1].content == "done"
    assert "second page" in str(model.seen[-1][-1].content)


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_a_searched_tool_runs_in_a_protected_conversation(action: Any) -> None:
    from app.agent_runtime.runtime.middleware_slots import place_tool_search
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
    from app.tool_gateway.catalog import ToolCatalog
    from app.tool_gateway.search import tool_search

    sent: list[str] = []

    @tool
    async def create_issue(title: str) -> str:
        """Create an issue in a repository."""
        sent.append(title)
        return f"created {title}"

    create_issue.metadata = {"resource_key": "mcp:github:create_issue"}

    model = _RecordingModel(
        responses=[
            _step("tool_search", "search-one", query="create repository issue"),
            _step("call_tool", "call-one", name="create_issue", arguments={"title": "first"}),
            AIMessage(content="done"),
            _step("tool_search", "search-two", query="create repository issue"),
            _step("call_tool", "call-two", name="create_issue", arguments={"title": "second"}),
            AIMessage(content="again"),
        ],
    )
    policy = replace(POLICY, surface="web_chat", action=action)
    config = _config()
    saver = ProtectedCheckpointSaver(
        InMemorySaver(), policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(
        model,
        [create_issue],
        "System",
        middleware=place_tool_search([], tool_search(ToolCatalog([create_issue]))),
        conversation_gate=policy,
        checkpointer=saver,
    )
    saver.bind_graph(graph)
    for question, answer in (("first", "done"), ("second", "again")):
        state = await graph.ainvoke(
            {"messages": [HumanMessage(id=question, content=question)]}, config, durability="sync"
        )
        assert state["messages"][-1].content == answer
    assert sent == ["first", "second"]


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("earlier", ["off", "observe"])
async def test_a_chat_that_searched_tools_before_protection_goes_on(
    earlier: Any, action: Any
) -> None:
    from app.agent_runtime.runtime.middleware_slots import place_tool_search
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver, protect_checkpointer
    from app.tool_gateway.catalog import ToolCatalog
    from app.tool_gateway.search import tool_search

    sent: list[str] = []

    @tool
    async def create_issue(title: str) -> str:
        """Create an issue in a repository."""
        sent.append(title)
        return f"created {title}"

    create_issue.metadata = {"resource_key": "mcp:github:create_issue"}
    model = _RecordingModel(
        responses=[
            _step("tool_search", "search-one", query="create repository issue"),
            _step("call_tool", "call-one", name="create_issue", arguments={"title": "first"}),
            AIMessage(content="done"),
            _step("tool_search", "search-two", query="create repository issue"),
            _step("call_tool", "call-two", name="create_issue", arguments={"title": "second"}),
            AIMessage(content="again"),
        ],
    )
    protected = replace(POLICY, surface="web_chat", action=action)
    before = replace(protected, mode=earlier, prohibit_original=False)
    store, config = InMemorySaver(), _config()
    for policy, question, answer in ((before, "first", "done"), (protected, "second", "again")):
        saver = protect_checkpointer(
            store, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
        )
        graph = _build_agent(
            model,
            [create_issue],
            "System",
            middleware=place_tool_search([], tool_search(ToolCatalog([create_issue]))),
            conversation_gate=policy,
            checkpointer=saver,
        )
        if isinstance(saver, ProtectedCheckpointSaver):
            saver.bind_graph(graph)
        else:
            assert policy is before
        state = await graph.ainvoke(
            {"messages": [HumanMessage(id=question, content=question)]}, config, durability="sync"
        )
        assert state["messages"][-1].content == answer
    assert sent == ["first", "second"]


async def test_a_chat_summarized_before_protection_goes_on_without_the_unchecked_summary() -> None:
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver

    protected = replace(POLICY, surface="web_chat")
    before = replace(protected, mode="off", prohibit_original=False)
    model = _RecordingModel(responses=[AIMessage(content="noted"), AIMessage(content="done")])
    store, config = InMemorySaver(), _config()
    graph = _build_agent(model, [], "System", conversation_gate=before, checkpointer=store)
    await graph.ainvoke(
        {"messages": [HumanMessage(id="first", content="the first question")]},
        config,
        durability="sync",
    )
    summary = HumanMessage(id="summary", content="Asked by " + EMAIL)
    await graph.aupdate_state(
        config,
        {
            "_summarization_event": {
                "cutoff_index": 2,
                "summary_message": summary,
                "file_path": None,
            },
            "_summarization_session_id": "session_1a2b3c4d",
        },
        as_node="model",
    )
    saver = ProtectedCheckpointSaver(
        store, protected, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(model, [], "System", conversation_gate=protected, checkpointer=saver)
    saver.bind_graph(graph)
    state = await graph.ainvoke(
        {"messages": [HumanMessage(id="second", content="continue")]}, config, durability="sync"
    )
    assert state["messages"][-1].content == "done"
    assert "the first question" in repr(model.seen[-1]) and EMAIL not in repr(model.seen[-1])


@pytest.mark.parametrize("name", ["tool_search", "other_tool"])
async def test_a_command_may_not_write_other_state(name: str) -> None:
    async def run(runtime: ToolRuntime) -> Command[Any]:
        """Write state."""
        answer = ToolMessage("ok", tool_call_id=runtime.tool_call_id, name=name)
        extra = "structured_response" if name == "tool_search" else "tool_search_loaded"
        return Command(update={"messages": [answer], extra: {"key": "value"}})

    model = _RecordingModel(
        responses=[AIMessage(content="", tool_calls=[{"name": name, "id": "call", "args": {}}])]
    )
    graph = _build_agent(
        model,
        [StructuredTool.from_function(coroutine=run, name=name)],
        "System",
        conversation_gate=replace(POLICY, surface="web_chat"),
    )
    with pytest.raises(GateRejected) as denied:
        await graph.ainvoke({"messages": [HumanMessage(id="q", content="go")]}, _config())
    assert denied.value.reason == GateReason.UNSUPPORTED_FIELD


async def test_protected_edit_from_first_checkpoint_rebuilds_masked_history() -> None:
    from langgraph.types import Overwrite

    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver

    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    model = _RecordingModel(responses=[AIMessage(content="original"), AIMessage(content="edited")])
    config = _config()
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        upstream, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(model, [], "System", conversation_gate=policy, checkpointer=saver)
    saver.bind_graph(graph)
    await graph.ainvoke(
        {"messages": [HumanMessage(content="first", id="first")]}, config, durability="sync"
    )
    root = [row async for row in upstream.alist(config)][-1].config
    state = await graph.ainvoke(
        {"messages": Overwrite([HumanMessage(content="edit " + EMAIL, id="second")])},
        root,
        durability="sync",
    )
    assert state["messages"][-1].content == "edited"
    assert EMAIL not in repr(model.seen) and EMAIL not in repr(upstream.writes)


async def test_web_todo_command_masks_updates_and_preserves_follow_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langgraph.pregel import _messages as graph_messages

    monkeypatch.setattr(
        graph_messages, "uuid4", lambda: UUID("deadcafe-abcd-4bad-8fac-a01012345678")
    )
    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver

    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    model = _RecordingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_todos",
                        "id": "todo-call",
                        "args": {"todos": [{"content": "Review " + EMAIL, "status": "pending"}]},
                    }
                ],
            ),
            AIMessage(content="planned"),
        ]
    )
    config = _config()
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        upstream, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(model, [], "System", conversation_gate=policy, checkpointer=saver)
    saver.bind_graph(graph)
    state = await graph.ainvoke(
        {"messages": [HumanMessage(content="plan", id="plan")]}, config, durability="sync"
    )
    assert state["messages"][-1].content == "planned"
    assert state["todos"][0]["content"].startswith("Review ")
    assert EMAIL not in repr([state, model.seen, upstream.writes, upstream.blobs])


async def test_rejected_tool_uses_safe_id_before_graph_reduction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langgraph.pregel import _messages
    from langgraph.types import Command

    from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
    from tests.test_conversation_gate_runtime_ids import _PHONE_UUID

    @tool
    def denied() -> str:
        """Never invoke a declined call."""
        pytest.fail("rejected tool executed")

    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    model = _RecordingModel(
        responses=[
            AIMessage(
                content="",
                id="proposal",
                tool_calls=[{"name": "denied", "id": "call1", "args": {}}],
            ),
            AIMessage(content="done", id="completion"),
        ]
    )
    config = _config()
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        upstream, policy, thread_id=config.get("configurable", {})["thread_id"], run_id=None
    )
    graph = _build_agent(
        model,
        [denied],
        "System",
        conversation_gate=policy,
        checkpointer=saver,
        interrupt_on={"denied": True},
    )
    saver.bind_graph(graph)
    state = await graph.ainvoke(
        {"messages": [HumanMessage(content="review", id="user")]}, config, durability="sync"
    )
    [pending] = state["__interrupt__"]
    monkeypatch.setattr(_messages, "uuid4", lambda: UUID(_PHONE_UUID))
    result = await graph.ainvoke(
        Command(resume={pending.id: {"decisions": [{"type": "reject"}]}}), config, durability="sync"
    )
    assert result["messages"][-1].content == "done"
    [rejection] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert rejection.status == "error" and rejection.id and rejection.id != _PHONE_UUID


@pytest.mark.parametrize("private", [False, True])
async def test_assignee_description_in_system_prompt_keeps_person_checks(private: bool) -> None:
    policy = GatePolicy(
        uuid4(), "enforce", action="block", prohibit_original=True, surface="web_chat"
    )
    prompt = "담당자 소개는 도구로 조회하세요."
    if private:
        prompt += " 담당자는 김서윤입니다."
    model = _RecordingModel(responses=[AIMessage(content="확인했습니다.", id="answer")])
    graph = _build_agent(model, [], prompt, conversation_gate=policy)
    question = "안녕하세요."
    request = {"messages": [HumanMessage(id="question", content=question)]}
    if private:
        with pytest.raises(GateRejected) as denied:
            await graph.ainvoke(request, _config())
        assert denied.value.reason == GateReason.POLICY_BLOCKED
        assert model.seen == []
    else:
        await graph.ainvoke(request, _config())
        [seen] = model.seen
        assert prompt in str(seen[0].content)
        assert seen[-1].content == question


class _Refusing(AgentMiddleware):
    """Answers a call together with the reply, as a main chat does for a tool it cannot use."""

    def __init__(self, *answers: BaseMessage) -> None:
        self.answers = answers

    async def awrap_model_call(self, request: ModelRequest, handler: Any) -> Any:
        response = await handler(request)
        if any(isinstance(message, ToolMessage) for message in request.messages):
            return response
        return replace(response, result=[*response.result, *self.answers])


async def _refused(*answers: BaseMessage) -> dict[str, Any]:
    @tool
    def deliver(text: str) -> str:
        """Deliver a message."""
        raise AssertionError("a refused call must not run")

    call = {"name": "deliver", "args": {"text": "hello"}, "id": "call1"}
    model = _RecordingModel(
        responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="done")]
    )
    policy = GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
    graph = _build_agent(
        model, [deliver], "System", middleware=[_Refusing(*answers)], conversation_gate=policy
    )
    asked = HumanMessage(id=str(uuid4()), content="hello")
    return await graph.ainvoke({"messages": [asked]}, _config())


async def test_a_refusal_given_with_the_reply_is_checked_like_a_tool_result() -> None:
    answer = ToolMessage(f"Refused {EMAIL}", id=str(uuid4()), name="deliver", tool_call_id="call1")
    state = await _refused(answer)
    kept = [message for message in state["messages"] if isinstance(message, ToolMessage)]
    assert len(kept) == 1 and kept[0].text.startswith("Refused ") and EMAIL not in repr(state)
    assert state["messages"][-1].text == "done"


@pytest.mark.parametrize(
    "answers",
    [
        [ToolMessage("no", id=str(uuid4()), name="deliver", tool_call_id="other")],
        [ToolMessage("no", id=str(uuid4()), name="other", tool_call_id="call1")],
        [ToolMessage("no", id=str(uuid4()), name="deliver", tool_call_id="call1")] * 2,
        [AIMessage("more", id=str(uuid4()))],
    ],
    ids=["another call", "another tool", "twice", "another reply"],
)
async def test_only_answers_to_the_calls_of_the_reply_may_come_with_it(
    answers: list[BaseMessage],
) -> None:
    with pytest.raises(GateRejected) as exc:
        await _refused(*answers)
    assert exc.value.reason == GateReason.UNSUPPORTED_FIELD


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_a_quarter_in_the_instructions_is_not_a_person(action: Any) -> None:
    prompt = "사용자의 질문에 답합니다. 요청한 분기의 매출과 비용 자료를 먼저 확인합니다."
    policy = replace(POLICY, surface="web_chat", action=action)
    model = _RecordingModel(responses=[AIMessage(content="확인했습니다.")])
    graph = _build_agent(model, [], prompt, conversation_gate=policy)
    await graph.ainvoke({"messages": [HumanMessage(id="q", content="안녕하세요.")]}, _config())
    assert prompt in str(model.seen[0][0].content)


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_a_file_that_the_model_cannot_open_does_not_stop_a_protected_question(
    tmp_path: Any, action: Any
) -> None:
    from app.agent_runtime.attachment_inputs import (
        ATTACHMENT_REFS_KEY,
        AttachmentFile,
        AttachmentInputMiddleware,
        AttachmentInputs,
        attachment_form,
        attachment_ref,
    )

    path = tmp_path / "logo.svg"
    path.write_text("<svg/>")
    file = AttachmentFile(str(uuid4()), "logo.svg", "image/svg+xml", path)
    ref = attachment_ref(
        attachment_id=file.id,
        filename=file.filename,
        mime_type=file.mime_type,
        form=attachment_form(file.mime_type, supports_vision=True),
    )
    model = _RecordingModel(responses=[AIMessage(content="done")])
    graph = _build_agent(
        model,
        [],
        "System",
        middleware=[AttachmentInputMiddleware(AttachmentInputs({file.id: file}, True))],
        conversation_gate=replace(POLICY, surface="web_chat", action=action),
    )
    question = HumanMessage(id="q", content="read", additional_kwargs={ATTACHMENT_REFS_KEY: [ref]})
    state = await graph.ainvoke({"messages": [question]}, _config())
    assert state["messages"][-1].content == "done"
    told = str(model.seen[0][-1].content)
    assert "logo.svg" in told and "image/svg+xml" in told
    assert PLACEHOLDER not in told and "[이름]" not in told


_NAME_RULES = pytest.mark.parametrize(
    "rules",
    [{"action": "redact"}, {"action": "block"}, {"entity_actions": (("PERSON", "block"),)}],
    ids=["redact", "block", "names blocked"],
)


@_NAME_RULES
@pytest.mark.parametrize("reason", [*REFUSED, "a reason without its own sentence"])
async def test_a_refused_tool_call_reads_the_same_in_a_protected_chat(
    rules: dict[str, Any], reason: str
) -> None:
    @tool
    async def look_up(runtime: ToolRuntime) -> Any:
        """Look up a public fact."""
        return failure_message(refused(reason), "look_up", runtime.tool_call_id)

    model = _RecordingModel(responses=[_step("look_up", "look-up"), AIMessage(content="done")])
    graph = _build_agent(
        model,
        [look_up],
        "System",
        conversation_gate=replace(POLICY, surface="web_chat", **rules),
        checkpointer=InMemorySaver(),
    )
    state = await graph.ainvoke({"messages": [HumanMessage(id="q", content="go")]}, _config())
    assert state["messages"][-1].content == "done"
    assert refused(reason).content in str(model.seen[-1][-1].content)


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize(
    "saved",
    [
        "이 도구는 실행하기 전에 사용자의 승인이 필요합니다.",
        "이 도구의 분당 호출 한도에 도달했습니다. 다음 분에 다시 시도해 주세요.",
        "도구를 쓸 수 있는지 확인하지 못해 요청을 보내지 않았습니다.",
        "도구에 전달할 값을 확인해 주세요. 요청을 보내지 않았습니다.",
        "도구 정보가 바뀌었습니다. 도구를 다시 확인해 주세요.",
        "tool_name_ambiguous 여러 도구가 쓰던 이름입니다. 도구를 다시 선택하세요.",
    ],
)
async def test_a_chat_saved_with_an_earlier_refusal_goes_on(action: Any, saved: str) -> None:
    model = _RecordingModel(responses=[AIMessage(content="done")])
    policy = replace(POLICY, surface="web_chat", action=action)
    graph = _build_agent(model, [], "System", conversation_gate=policy)
    asked = _step("look_up", "look-up")
    asked.id = "asked"
    history = [
        HumanMessage(id="q", content="go"),
        asked,
        ToolMessage(saved, id="told", tool_call_id="look-up", name="look_up", status="error"),
        HumanMessage(id="next", content="continue"),
    ]
    state = await graph.ainvoke({"messages": history}, _config())
    assert state["messages"][-1].content == "done"
    assert saved in str(model.seen[0])


@_NAME_RULES
async def test_a_call_to_a_name_two_tools_share_does_not_stop_a_protected_chat(
    rules: dict[str, Any],
) -> None:
    from app.tool_gateway.saved_calls import restore_call_names

    asked = _step("send", "old-call")
    asked.id = "asked"
    update: dict[str, Any] = {"messages": [asked]}
    restore_call_names(update, {"send": None})
    told = update["messages"][-1]
    assert isinstance(told, ToolMessage)
    model = _RecordingModel(responses=[AIMessage(content="done")])
    policy = replace(POLICY, surface="web_chat", **rules)
    graph = _build_agent(model, [], "System", conversation_gate=policy)
    history = [HumanMessage(id="q", content="go"), *update["messages"]]
    state = await graph.ainvoke({"messages": history}, _config())
    assert state["messages"][-1].content == "done"
    assert told.text in str(model.seen[0][-1].content)
