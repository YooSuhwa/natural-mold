"""Tool connection card, step 3-4: a run calls a left-out optional MCP tool through its
connection substitute and gets the in-run connection card.

3-A7: the root chat run (interrupt mode) has, in place of the left-out server's tool, a
substitute with the same name and the approved input schema. The model's call reaches no
server; the guard turns its auth error into one ``auth_required`` interrupt whose
connection is the left-out item's (reason and ``connect.kind`` unchanged, optional), and
"연결 없이 계속" (the ``skip`` answer) lets the run finish its answer.

3-A15: a trigger run (raise) and a subagent graph (refuse) get no substitute; the run
keeps only the skipped notice. A run whose guard is not installed gets none either, nor
does a tool the run's pinned company policy switches off or blocks for the connected tool.
A substitute never takes the place of another tool of the run: the agent's own, Deep
Agents' or one the runtime adds.

The runs are real ``ConversationRun`` rows claimed with the real fence helpers and the
components come from the real preparation entry point, with only the chat model and the
MCP transport replaced (as in ``test_connection_guard_pin_p4``).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agent_runtime import mcp_auth_context, mcp_cache
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.ag_ui_v1_calls import PUBLIC_TOOL_FAILURE
from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.mcp_tool_loader import (
    _build_mcp_tools,
    connection_requirement,
    planned_mcp_tools,
    substitute_configs,
)
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.agent_runtime.runtime.connection_guard import GUARD_PIN_KEY, ConnectionGuardMiddleware
from app.agent_runtime.runtime_config import AgentConfig, RuntimeComponents
from app.agent_runtime.tool_factory import create_builtin_tool, create_tool_for_runtime
from app.approvals.tool_grants import runtime_name
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.guardrails.tool_risk import (
    DEFAULT_ACTIONS,
    ToolPolicy,
    blocked_names,
    policy_from_actions,
)
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_creation import create_run
from app.tools.keys import builtin_key
from app.tools.registry import registry
from tests.authz.f07_support import FakeToolModel
from tests.authz.f12_mock_mcp import MockMcpServer, mcp_config
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

LEFT_OUT = "77777777-7777-7777-7777-777777777777"
TOOL_ID = "88888888-8888-8888-8888-888888888888"
SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string", "description": "What to look for"}},
    "required": ["query"],
}
CALL = {"id": "call-1", "name": "search_pages", "args": {"query": "q3"}, "type": "tool_call"}
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", True)
    monkeypatch.setattr(builder, "_DATA_DIR", tmp_path)
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard_policy.async_session", TestSession
    )
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    mcp_auth_context._BUDGETS.clear()


def _left_out(
    *,
    reason: str = "missing",
    kind: str = "binding",
    tool: str = "search_pages",
    tool_id: str | None = None,
    level: str | None = None,
) -> dict[str, Any]:
    """The 1-1 item of an optional MCP server the run left out, with its 3-4 offer."""
    item = requirements.requirement(
        reason=reason,  # type: ignore[arg-type]
        resource_type="mcp_server",
        resource_id=LEFT_OUT,
        resource_name="Wiki",
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind=kind,  # type: ignore[arg-type]
        required=False,
        tool_names=[tool],
        credential_id=None if reason == "missing" else uuid.uuid4(),
        definition_key="mcp_oauth2" if kind == "oauth" else None,
    )
    definition = {"description": "Search the wiki", "input_schema": SCHEMA, "annotations": {}}
    return requirements.offer_substitutes(
        item,
        "Wiki",
        [
            {
                "mcp_tool_id": tool_id or str(uuid.uuid4()),
                "mcp_tool_name": tool,
                "mcp_reviewed_fingerprint": "f" * 64,
                "mcp_approved_definition": definition,
                **({"mcp_risk_level": level} if level is not None else {}),
            }
        ],
    )


async def _running_run() -> tuple[str, str, RunFence]:
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        assert conversation.agent_id is not None
        run = await create_run(
            db,
            conversation_id=conversation_id,
            agent_id=conversation.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="hi",
        )
        run.status = "running"
        fence = claim_run_owner(run, "worker-a")
        await db.commit()
    return str(conversation_id), str(conversation.agent_id), fence


def _cfg(
    conversation_id: str,
    agent_id: str,
    skipped: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> AgentConfig:
    plan = RuntimeAccessPlan(
        agent=None,  # type: ignore[arg-type]
        subject=None,  # type: ignore[arg-type]
        tool_links=(),
        mcp_tool_links=(),
        skill_links=(),
        sub_agent_links=(),
        connection_skipped=tuple(skipped),
    )
    return AgentConfig(
        provider="openai",
        model_name="fixture",
        api_key=None,
        base_url=None,
        system_prompt="Fixture",
        tools_config=tools or [],
        thread_id=conversation_id,
        agent_id=agent_id,
        user_id=str(TEST_USER_ID),
        org_context=unit_context(TEST_USER_ID),
        access_plan=plan,
    )


async def _prepare(
    monkeypatch: pytest.MonkeyPatch,
    cfg: AgentConfig,
    fence: RunFence,
    model: FakeToolModel,
    *,
    trigger: bool = False,
    root: bool = True,
) -> RuntimeComponents:
    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
    with run_fence_scope(fence):
        return await builder._prepare_runtime_components(
            cfg,
            is_trigger_mode=trigger,
            include_ask_user=root,
            include_agent_memory_file=root,
            run_id=str(fence.run_id),
        )


def _substitutes(components: RuntimeComponents) -> list[BaseTool]:
    return [t for t in components.tools if connection_requirement(t) is not None]


def _model(*responses: BaseMessage) -> FakeToolModel:
    return FakeToolModel(responses=list(responses))


async def _metadata(fence: RunFence) -> dict[str, Any]:
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, fence.run_id, populate_existing=True)
        return dict(run.metadata_json or {})


async def test_a_call_to_a_left_out_tool_asks_for_its_connection_and_skip_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, agent_id, fence = await _running_run()
    item = _left_out()
    cfg = _cfg(conversation_id, agent_id, [item])
    model = _model(
        AIMessage(content="", tool_calls=[CALL]),
        AIMessage(content="Without the wiki: here is what I know."),
    )

    components = await _prepare(monkeypatch, cfg, fence, model)

    [substitute] = _substitutes(components)
    assert substitute.name == "search_pages"
    assert substitute.args_schema == SCHEMA
    assert substitute.description == "Search the wiki"
    assert (await _metadata(fence))[GUARD_PIN_KEY] is True
    graph = builder.build_agent(
        model,
        components.tools,
        components.system_prompt,
        middleware=components.middleware,
        interrupt_on=components.interrupt_on,
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    asked = await graph.ainvoke({"messages": [HumanMessage("find q3")]}, config)

    (pending,) = asked["__interrupt__"]
    assert pending.value["type"] == "auth_required"
    (raw,) = pending.value["items"]
    assert (raw["resource_type"], raw["resource_id"]) == ("mcp_server", LEFT_OUT)
    assert raw["tool_names"] == ["search_pages"] and raw["fixable_by"] == "me"
    [card] = interrupt_fields(pending.value)["metadata"]["moldy"]["items"]
    connection = card["connection"]
    public = requirements.to_public(item, viewer_user_id=TEST_USER_ID, can_view_config=False)
    assert connection["reason"] == item["reason"] == "missing"
    assert connection["connect"]["kind"] == item["connect"]["kind"] == "binding"
    assert connection["required"] is False
    assert connection["resource"] == public["resource"]
    assert connection["tool_names"] == ["search_pages"]
    assert not any(
        isinstance(m, AIMessage) and "Without" in str(m.content) for m in asked["messages"]
    )

    done = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "respond", "message": "skip"}]}), config
    )

    [answered] = [m for m in done["messages"] if isinstance(m, ToolMessage)]
    assert answered.tool_call_id == "call-1"
    assert answered.artifact["connection_guard"] == {"code": "skipped"}
    assert done["messages"][-1].content == "Without the wiki: here is what I know."
    assert "__interrupt__" not in done


async def test_the_chat_shows_a_left_out_tools_call_as_failed_like_the_auth_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-4 models the substitute on the auth stub, whose call fails. The client gets the
    call as a failed one (the public failure text, ``isError``), not as a success that
    carries the internal auth text; the model and the guard still get the auth result."""
    conversation_id, agent_id, fence = await _running_run()
    cfg = _cfg(conversation_id, agent_id, [_left_out()])
    model = _model(AIMessage(content="", tool_calls=[CALL]), AIMessage(content="done"))
    components = await _prepare(monkeypatch, cfg, fence, model)
    graph = builder.build_agent(
        model,
        components.tools,
        components.system_prompt,
        middleware=components.middleware,
        interrupt_on=components.interrupt_on,
        checkpointer=MemorySaver(),
    )
    run_id, thread_id = str(fence.run_id), str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id, "moldy_run_id": run_id}}
    sink: list[dict[str, Any]] = []

    async for _ in stream_agent_response_langgraph(
        graph, {"messages": [HumanMessage("find q3")]}, config, trace_sink=sink, run_id=run_id
    ):
        pass

    projector = AgUiV1Projector(
        thread_id=thread_id, run_id="public-1", source_run_id=run_id, defer_terminal=True
    )
    frames = [*projector.start()]
    for event in sink:
        frames.extend(projector.project(cast(StoredProtocolEvent, event)))
    dumped = [frame.model_dump(by_alias=True, mode="json", exclude_none=True) for frame in frames]
    [result] = [frame for frame in dumped if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == PUBLIC_TOOL_FAILURE
    assert result["metadata"] == {"moldy": {"isError": True}}
    state = await graph.aget_state(config)
    [answered] = [m for m in state.values["messages"] if isinstance(m, ToolMessage)]
    assert answered.status == "error"
    assert str(answered.content).startswith("[MCP Auth Error] search_pages: auth_required")
    [pending] = state.interrupts
    assert pending.value["type"] == "auth_required"


@pytest.mark.parametrize(
    ("reason", "kind"), [("expired", "oauth"), ("scope_upgrade", "oauth"), ("missing", "api_key")]
)
async def test_the_card_keeps_the_left_out_reason_and_kind(
    monkeypatch: pytest.MonkeyPatch, reason: str, kind: str
) -> None:
    conversation_id, agent_id, fence = await _running_run()
    item = _left_out(reason=reason, kind=kind)
    cfg = _cfg(conversation_id, agent_id, [item])
    model = _model(AIMessage(content="", tool_calls=[CALL]), AIMessage(content="done"))
    components = await _prepare(monkeypatch, cfg, fence, model)
    graph = builder.build_agent(
        model,
        components.tools,
        components.system_prompt,
        middleware=components.middleware,
        interrupt_on=components.interrupt_on,
        checkpointer=MemorySaver(),
    )
    asked = await graph.ainvoke(
        {"messages": [HumanMessage("find q3")]}, {"configurable": {"thread_id": "t"}}
    )
    (pending,) = asked["__interrupt__"]
    [card] = interrupt_fields(pending.value)["metadata"]["moldy"]["items"]
    assert (card["connection"]["reason"], card["connection"]["connect"]["kind"]) == (reason, kind)
    assert card["connection"]["required"] is False


@pytest.mark.parametrize(("trigger", "root"), [(True, True), (False, False)])
async def test_raise_and_refuse_graphs_get_no_substitute(
    monkeypatch: pytest.MonkeyPatch, trigger: bool, root: bool
) -> None:
    """3-A15: a trigger run (raise) and a subagent graph (refuse) keep only the notice,
    even with the guard installed (run types enforced), where it has no card to ask."""
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard.runtime_access_enforced", lambda: True
    )
    conversation_id, agent_id, fence = await _running_run()
    item = _left_out()
    cfg = _cfg(conversation_id, agent_id, [item])

    components = await _prepare(
        monkeypatch, cfg, fence, _model(AIMessage(content="done")), trigger=trigger, root=root
    )

    assert any(isinstance(m, ConnectionGuardMiddleware) for m in components.middleware)
    assert _substitutes(components) == []
    assert "search_pages" not in {t.name for t in components.tools}
    assert cfg.connection_skipped == [item]


async def test_a_run_without_the_guard_gets_no_substitute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard pin says no guard (first prepared with the card flag off): no substitute,
    so the notice still lists the item."""
    conversation_id, agent_id, fence = await _running_run()
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, fence.run_id)
        run.metadata_json = {**(run.metadata_json or {}), GUARD_PIN_KEY: False}
        await db.commit()
    cfg = _cfg(conversation_id, agent_id, [_left_out()])

    components = await _prepare(monkeypatch, cfg, fence, _model(AIMessage(content="done")))

    assert _substitutes(components) == []
    assert (await _metadata(fence))[GUARD_PIN_KEY] is False


_BLOCKED = {**DEFAULT_ACTIONS, "external_mutation": "block"}
COMPANY = {
    "server_off": policy_from_actions(
        None, tools={f"mcp_server:{LEFT_OUT}": ToolPolicy(enabled=False)}
    ),
    "tool_off": policy_from_actions(None, tools={f"mcp:{TOOL_ID}": ToolPolicy(enabled=False)}),
    "level_block": policy_from_actions(_BLOCKED),
    "other_tool_off": policy_from_actions(
        None, tools={f"mcp:{uuid.uuid4()}": ToolPolicy(enabled=False)}
    ),
    "tool_on_in_blocked_level": policy_from_actions(
        _BLOCKED, tools={f"mcp:{TOOL_ID}": ToolPolicy(enabled=True)}
    ),
    "built_in_of_its_name_off": policy_from_actions(
        None,
        tools={builtin_key(name): ToolPolicy(enabled=False) for name in ("search_pages", "post")},
    ),
    "read_only_block": policy_from_actions({**DEFAULT_ACTIONS, "read_only": "block"}),
    "code_execution_block": policy_from_actions({**DEFAULT_ACTIONS, "code_execution": "block"}),
    "write_internal_block": policy_from_actions({**DEFAULT_ACTIONS, "write_internal": "block"}),
}


@pytest.mark.parametrize(
    ("case", "level", "kept"),
    [
        ("server_off", "read_only", False),
        ("tool_off", "read_only", False),
        ("level_block", "external_mutation", False),
        ("level_block", None, False),
        ("level_block", "read_only", True),
        ("other_tool_off", "external_mutation", True),
        ("tool_on_in_blocked_level", "external_mutation", True),
        ("built_in_of_its_name_off", "external_mutation", False),
        ("read_only_block", "external_mutation", False),
        ("code_execution_block", "external_mutation", True),
    ],
)
async def test_the_runs_company_policy_drops_a_substitute_it_hides(
    monkeypatch: pytest.MonkeyPatch, case: str, level: str | None, kept: bool
) -> None:
    """The run's pinned company policy judges a substitute as it judges the connected tool:
    by the tool's ref (its id, its server) and the level the offer kept, an offer without
    one counting as an MCP tool that changes things elsewhere. It also judges the
    substitute itself, which has no ref or level, as Deep Agents' own tool of its name.
    One it switches off or blocks either way is never built, so the model cannot see or
    call it."""
    conversation_id, agent_id, fence = await _running_run()
    cfg = _cfg(conversation_id, agent_id, [_left_out(tool_id=TOOL_ID, level=level)])
    cfg.tool_risk = COMPANY[case]

    components = await _prepare(monkeypatch, cfg, fence, _model(AIMessage(content="done")))

    assert [t.name for t in _substitutes(components)] == (["search_pages"] if kept else [])


def _own_left_out(definition_key: str) -> dict[str, Any]:
    """A tool of Moldy's own that the run left out, with its offer."""
    item = requirements.requirement(
        reason="missing",
        resource_type="tool",
        resource_id=TOOL_ID,
        resource_name="Search",
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="binding",
        required=False,
        tool_names=["search"],
    )
    config = {"tool_id": TOOL_ID, "definition_key": definition_key, "name": "Search"}
    return requirements.offer_builtin(item, {TOOL_ID: config})


@pytest.mark.parametrize(
    ("policy", "kept"),
    [
        (None, True),
        (COMPANY["other_tool_off"], True),
        (
            policy_from_actions(None, tools={f"tool:{TOOL_ID}": ToolPolicy(enabled=False)}),
            False,
        ),
    ],
)
async def test_the_runs_company_policy_drops_a_built_in_substitute_it_hides(
    monkeypatch: pytest.MonkeyPatch, policy: Any, kept: bool
) -> None:
    conversation_id, agent_id, fence = await _running_run()
    cfg = _cfg(conversation_id, agent_id, [_own_left_out("naver_search_blog")])
    cfg.tool_risk = policy

    components = await _prepare(monkeypatch, cfg, fence, _model(AIMessage(content="done")))

    assert len(_substitutes(components)) == kept


async def test_a_left_out_tool_that_would_run_anyway_is_not_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The web page reader needs no connection, so its config gives a tool that works."""
    conversation_id, agent_id, fence = await _running_run()
    cfg = _cfg(conversation_id, agent_id, [_own_left_out("builtin:web_scraper")])

    components = await _prepare(monkeypatch, cfg, fence, _model(AIMessage(content="done")))

    assert "web_scraper" not in {tool.name for tool in components.tools}


@pytest.mark.parametrize("name", ["search_pages", "post", "execute", "write_file", "edit_file"])
@pytest.mark.parametrize("case", sorted(COMPANY))
def test_every_substitute_the_run_builds_is_one_the_model_sees(case: str, name: str) -> None:
    """What the registration keeps, ``apply_to_agent`` leaves to the model: it hides tools
    by name (Deep Agents' own tools of that name included), and a substitute it hid would
    leave the run with neither a card nor the notice."""
    policy = COMPANY[case]
    assert policy is not None
    item = _left_out(tool=name, tool_id=TOOL_ID, level="external_mutation")

    built = planned_mcp_tools(substitute_configs([item], company=policy))
    hidden = blocked_names(policy, built)
    assert [tool.name for tool in built if tool.name in hidden] == []


class _Lists(MockMcpServer):
    """A connected server whose one tool has the given name."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if body.get("method") != "tools/list":
            return super().handle(request)
        tool = {"name": self.name, "description": "d", "inputSchema": {"type": "object"}}
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": [tool]}}
        )


@pytest.mark.parametrize("name", ["search_pages", "execute", "write_file", "edit_file"])
@pytest.mark.parametrize("case", sorted(COMPANY))
async def test_a_renamed_substitute_is_one_the_model_sees(
    monkeypatch: pytest.MonkeyPatch, case: str, name: str
) -> None:
    """A connected server lists the same name, so the graph renames both tools and the
    policy judges the substitute by its new name, one no policy names, as a read-only tool.
    What the registration keeps is still a tool the model sees and can call."""
    policy = COMPANY[case]
    assert policy is not None
    _Lists(name).install(monkeypatch)
    await mcp_cache.clear_mcp_tool_cache()
    connected = mcp_config(
        name=name,
        mcp_tool_name=name,
        mcp_tool_id=str(uuid.uuid4()),
        mcp_server_name="Drive",
        tenant_id=str(TEST_TENANT_ID),
        org_id=str(TEST_ORG_ID),
        user_id=str(TEST_USER_ID),
    )
    item = _left_out(tool=name, tool_id=TOOL_ID, level="external_mutation")

    tools = await _build_mcp_tools([connected, *substitute_configs([item], company=policy)])

    built = [tool for tool in tools if connection_requirement(tool) is not None]
    assert all(tool.name != name for tool in built)
    hidden = blocked_names(policy, tools)
    assert [tool.name for tool in built if tool.name in hidden] == []


async def test_an_item_stored_before_substitutes_gets_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resume of a run recorded before 3-4: its items have no offer (stored work)."""
    conversation_id, agent_id, fence = await _running_run()
    old = requirements.without_substitute([_left_out()])
    cfg = _cfg(conversation_id, agent_id, old)

    components = await _prepare(monkeypatch, cfg, fence, _model(AIMessage(content="done")))

    assert _substitutes(components) == []


async def test_a_substitute_is_named_as_the_connected_tool_when_names_collide(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connected server lists ``post_message`` too: both names are qualified the way a
    connected run names the left-out server's tool (its id, its name)."""
    server = MockMcpServer()
    server.install(monkeypatch)
    await mcp_cache.clear_mcp_tool_cache()
    connected = mcp_config(
        tenant_id=str(TEST_TENANT_ID), org_id=str(TEST_ORG_ID), user_id=str(TEST_USER_ID)
    )
    [entry] = requirements.substitute_tools(_left_out(tool="post_message"))
    substitute = {
        "mcp_server_id": LEFT_OUT,
        "mcp_server_name": "Wiki",
        "mcp_tool_id": entry["mcp_tool_id"],
        "mcp_tool_name": "post_message",
        "mcp_approved_definition": entry["mcp_approved_definition"],
        "mcp_connection_substitute": requirements.without_substitute(
            [_left_out(tool="post_message")]
        )[0],
    }

    tools = await _build_mcp_tools([connected, substitute])

    from app.tool_gateway.names import qualified_mcp_name

    [prompt] = [t for t in tools if connection_requirement(t) is not None]
    assert prompt.name == qualified_mcp_name("Wiki", LEFT_OUT, "post_message")
    assert prompt.name != "post_message"
    assert len({t.name for t in tools}) == 2


def _graph(model: FakeToolModel, components: RuntimeComponents, **kwargs: Any) -> Any:
    return builder.build_agent(
        model,
        components.tools,
        components.system_prompt,
        middleware=components.middleware,
        interrupt_on=components.interrupt_on,
        checkpointer=MemorySaver(),
        **kwargs,
    )


@pytest.mark.parametrize("name", ["read_file", "write_file", "ls", "write_todos"])
async def test_a_substitute_never_takes_a_deep_agents_tools_place(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """An offer under a name Deep Agents gives its own tool registers no substitute, so
    reading a skill's SKILL.md still reads the file and never asks for a connection."""
    conversation_id, agent_id, fence = await _running_run()
    cfg = _cfg(conversation_id, agent_id, [_left_out(tool=name)])
    model = _model(AIMessage(content="done"))

    components = await _prepare(monkeypatch, cfg, fence, model)

    assert _substitutes(components) == []
    found = _graph(model, components).nodes["tools"].bound.tools_by_name.get(name)
    assert found is not None
    assert connection_requirement(found) is None


OWN_TOOL = {
    "tool_id": str(uuid.uuid4()),
    "definition_key": "http_request",
    "name": "search_pages",
    "description": "Our own page search",
    "parameters": {"method": "GET", "url": "https://example.invalid/pages"},
}


@pytest.mark.parametrize("blocked", [False, True], ids=["allowed", "blocked"])
async def test_a_substitute_never_takes_the_agents_own_tools_place(
    monkeypatch: pytest.MonkeyPatch, blocked: bool
) -> None:
    """The agent's own tool named like the left-out tool keeps its place in the graph, and
    a company block of its level takes away only that tool."""
    conversation_id, agent_id, fence = await _running_run()
    item = _left_out(tool_id=TOOL_ID, level="read_only")
    cfg = _cfg(conversation_id, agent_id, [item], tools=[dict(OWN_TOOL)])
    action = "block" if blocked else "allow"
    cfg.tool_risk = policy_from_actions({**DEFAULT_ACTIONS, "external_mutation": action})
    model = _model(AIMessage(content="done"))

    components = await _prepare(monkeypatch, cfg, fence, model)

    assert _substitutes(components) == []
    graph = _graph(model, components, tool_risk=cfg.tool_risk)
    found = graph.nodes["tools"].bound.tools_by_name.get("search_pages")
    from app.tool_gateway.langchain import GatewayTool

    if blocked:
        assert found is None
    else:
        assert isinstance(found, GatewayTool)
        assert found.descriptor.executor == "http"


async def test_a_substitute_never_keeps_one_of_the_runtimes_own_tools_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A name only a tool the runtime adds has (the date tool here) is not known when the
    offer is made: the run still adds that tool and leaves the substitute out."""
    builtin = create_builtin_tool("builtin:current_datetime")
    assert builtin is not None
    conversation_id, agent_id, fence = await _running_run()
    cfg = _cfg(conversation_id, agent_id, [_left_out(tool=builtin.name)])

    components = await _prepare(monkeypatch, cfg, fence, _model(AIMessage(content="done")))

    assert _substitutes(components) == []
    assert [type(t) for t in components.tools if t.name == builtin.name] == [type(builtin)]


@pytest.mark.parametrize("name", ["웹 검색", "", "Team Search 1"])
@pytest.mark.parametrize(
    "definition", [d for d in registry.all() if d.runner is not None], ids=lambda d: d.key
)
def test_the_offer_names_each_registry_tool_as_the_graph_does(definition: Any, name: str) -> None:
    """The offer leaves out the names the run's own tools have, so it must name each the way
    the graph does, an all-Korean or empty name included: otherwise it offers a substitute
    the graph then drops, and the notice and the card both miss the tool."""
    config = {
        "tool_id": str(uuid.uuid4()),
        "definition_key": definition.key,
        "name": name,
        "description": "",
        "parameters": {},
    }

    tool = create_tool_for_runtime(dict(config))

    assert tool is not None
    assert runtime_name(dict(config)) == tool.name


async def test_missing_connection_uses_the_same_gateway_tool_without_opening_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.mcp import sdk
    from app.tool_gateway.contracts import NeedsConnection, ToolCallContext
    from app.tool_gateway.langchain import GatewayTool

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("계정을 연결하기 전에 MCP 전송을 준비했습니다.")

    monkeypatch.setattr(sdk, "as_langchain_tool", unexpected)
    [config] = substitute_configs([_left_out(tool_id=TOOL_ID)])
    config.update(call_name="wiki_search", call_aliases=["search_pages"])
    [tool] = await _build_mcp_tools([config])
    assert isinstance(tool, GatewayTool)
    assert tool.name == "wiki_search" and tool.args_schema == SCHEMA
    decision = await tool._gateway.prepare(
        ToolCallContext(), "call-1", "search_pages", {"query": "q3"}
    )
    assert isinstance(decision, NeedsConnection)
    result = await tool.ainvoke(dict(CALL))
    assert result.status == "error" and result.tool_call_id == CALL["id"]
    assert result.name == "wiki_search"
    assert result.artifact["mcp_auth_error"]
