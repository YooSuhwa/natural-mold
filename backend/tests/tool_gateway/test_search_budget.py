"""Limits and summaries count the tools a model call sends, not every attached tool."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models import FakeListChatModel, ModelProfile
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.attachment_inputs import AttachmentInputMiddleware, AttachmentInputs
from app.agent_runtime.moldy_budget import MainInputLimitExceeded
from app.agent_runtime.runtime_agent_builder import build_agent
from tests.test_attachment_inputs import _file, _human, _ref
from tests.tool_gateway.test_search_wiring import _entry
from tests.tool_gateway.test_tool_search import ASK, NAME, _call, _Script

PROFILE: ModelProfile = {"max_input_tokens": 128_000}
ASKS = {NAME: {"allowed_decisions": ["approve", "reject"]}}
TITLES = ["로그인", "로그아웃"]
STEPS = [
    _call("tool_search", "find", query=NAME),
    *(_call("call_tool", title, name=NAME, arguments={"title": title}) for title in TITLES),
    AIMessage("완료"),
]


@dataclass
class _Sent:
    """The tool tokens of each model call. A summary would be a call without tools."""

    tools: list[int] = field(default_factory=list)
    calls: int = 0

    def expect_no_summary(self) -> None:
        assert self.calls == len(self.tools) == len(STEPS)
        assert self.tools[0] <= 10_000


class _Meter(_Script):
    sent: Any

    def bind_tools(self, tools: Any, **options: Any) -> Any:
        self.sent.tools.append(count_tokens_approximately([], tools=list(tools)))
        return super().bind_tools(tools, **options)

    def _generate(self, messages: Any, *args: Any, **options: Any) -> Any:
        self.sent.calls += 1
        return super()._generate(messages, *args, **options)


def _long_tools(ran: list[str]) -> list[Any]:
    tools = [_entry(f"entry_{n}", ran) for n in range(399)] + [_entry(NAME, ran)]
    for tool in tools:
        tool.description *= 21
    assert count_tokens_approximately([], tools=list(tools)) > 300 * len(tools)
    return tools


def _agent(
    place: str, ran: list[str], prompt: str = "돕습니다.", **options: Any
) -> tuple[Any, _Sent]:
    sent = _Sent()
    model = _Meter(steps=STEPS, offered=[], sent=sent, profile=PROFILE)
    tools: list[Any] = _long_tools(ran)
    options["interrupt_on"] = ASKS
    if place == "pins":
        for pin in tools[:-1]:
            pin.metadata = {**pin.metadata, "pinned": True}
    if place == "main":
        from app.agent_runtime.moldy_platform import tool
        from app.services.moldy_platform import read

        tools.append(tool(read))
    if place == "child":
        helper = {"name": "helper", "description": "등록을 돕습니다.", "system_prompt": "돕습니다."}
        options = {"subagents": [{**helper, "tools": tools, "model": model, "interrupt_on": ASKS}]}
        task = _call("task", "task", description=ASK, subagent_type="helper")
        model, tools = _Script(steps=[task, AIMessage("완료")], offered=[], profile=PROFILE), []
    return build_agent(model, tools, prompt, checkpointer=InMemorySaver(), **options), sent


def _config() -> Any:
    return {"configurable": {"thread_id": str(uuid4())}}


async def _find_approve_run(graph: Any, first: Any, config: Any, ran: list[str]) -> None:
    state = await graph.ainvoke(first, config, durability="sync")
    for times, title in enumerate(TITLES):
        [action] = state["__interrupt__"][0].value["action_requests"]
        assert (action["name"], action["args"], ran) == (NAME, {"title": title}, [NAME] * times)
        approve = Command(resume={"decisions": [{"type": "approve"}]})
        state = await graph.ainvoke(approve, config, durability="sync")
    assert (state["messages"][-1].text, ran) == ("완료", [NAME, NAME])


@pytest.mark.parametrize("place", ["agent", "main", "child"])
async def test_the_first_question_reaches_one_of_400_long_tools(place: str) -> None:
    ran: list[str] = []
    graph, sent = _agent(place, ran)
    first = {"messages": [HumanMessage(ASK, id="q")]}
    await _find_approve_run(graph, first, _config(), ran)
    sent.expect_no_summary()


async def test_an_attached_file_reaches_an_agent_with_400_long_tools(tmp_path: Path) -> None:
    ran: list[str] = []
    file = _file(tmp_path, "minutes.txt", "text/plain", b"minutes")
    files = {file.id: file}
    load, receipt = AsyncMock(return_value=files), AsyncMock()
    inputs = AttachmentInputs(files, False, load=load, receipt=receipt)
    graph, sent = _agent("agent", ran, middleware=[AttachmentInputMiddleware(inputs)])
    first = {"messages": [_human(ASK, [_ref(file, "text")])]}
    await _find_approve_run(graph, first, _config(), ran)
    sent.expect_no_summary()


@pytest.mark.parametrize(
    ("place", "words", "error"),
    [
        ("agent", 120_000, ContextOverflowError),
        ("main", 120_000, MainInputLimitExceeded),
        ("pins", 1, ContextOverflowError),
    ],
)
async def test_a_request_too_long_to_send_still_stops(
    place: str, words: int, error: type[Exception]
) -> None:
    graph, sent = _agent(place, [], prompt="긴 지침 " * words)
    question = HumanMessage(ASK, id="q")
    with pytest.raises(error):
        await graph.ainvoke({"messages": [question]}, _config(), durability="sync")
    assert not sent.calls


def test_a_backup_model_is_judged_by_the_tools_it_would_get() -> None:
    from app.llm_gateway.middleware import _compatible
    from app.tool_gateway.catalog import ToolCatalog
    from app.tool_gateway.search import tool_search

    tools = _long_tools([])
    pair = tool_search(ToolCatalog(tools))
    search = [tool for layer in pair for tool in getattr(layer, "tools", ())]
    backup = FakeListChatModel(responses=["완료"], profile={"max_input_tokens": 32_000})
    request = ModelRequest(model=backup, messages=[HumanMessage(ASK)], tools=[*search, *tools])
    assert _compatible(request, [backup]) == [backup]
    assert not _compatible(request.override(tools=[*tools]), [backup])


async def test_a_leased_first_question_reaches_one_of_400_long_tools(
    db: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.runtime_hydration_guard import post_marker_execution
    from app.agent_runtime.tool_access_policy import ToolOrigin
    from app.models.conversation_run import ConversationRun
    from app.services import agent_execution_runtime
    from app.tools.keys import ref_of
    from tests.authz import prepared_materialization_testkit as kit

    sent = _Sent()

    class Factory(kit.ScriptedFactory):
        def __call__(self, spec: Any, guard: Any) -> Any:
            owned = super().__call__(spec, guard)
            owned.model.profile = PROFILE
            return owned

    def bind_tools(self: Any, tools: Any, **_: Any) -> Any:
        sent.tools.append(count_tokens_approximately([], tools=list(tools)))
        return self

    monkeypatch.setattr(kit.GuardedScriptedModel, "bind_tools", bind_tools)
    registry = kit.fresh_registry(monkeypatch)
    queued = await kit.queued_run(db)
    scope = queued.graph.context
    run = await db.get_one(ConversationRun, queued.run_id)
    run.tenant_id, run.org_id = scope.tenant_id, scope.org_id
    await db.commit()
    ran: list[str] = []
    tools = _long_tools(ran)
    prepared = kit.inputs(
        tmp_path,
        thread_id=str(queued.graph.conversation_ids[0]),
        messages=(HumanMessage(ASK),),
        tools=tuple(tools),
        tool_origins=tuple(ToolOrigin(t.name, "mcp", ref_of(t).key) for t in tools),
        interrupt_on=ASKS,
    )

    async def schedule(_lease: Any) -> None:
        return None

    lease = await agent_execution_runtime.materialize_prepared_execution(
        queued.request,
        prepare_inputs=kit.resolver(prepared),
        schedule=schedule,
        seams=kit.seams(Factory({"root": STEPS})),
    )
    try:
        with post_marker_execution(str(queued.run_id)):
            first = {"messages": list(lease.messages)}
            await _find_approve_run(lease.runnable, first, dict(lease.config), ran)
        sent.calls = len(kit.SENDS)
        sent.expect_no_summary()
    finally:
        await registry.terminalize(queued.run_id)
