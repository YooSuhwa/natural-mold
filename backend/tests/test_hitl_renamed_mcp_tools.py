"""A saved approval ask still stops an MCP tool the run renamed, or one Deep Agents adds.

A ``human_in_the_loop`` entry names a tool the way it was saved: by its name (what the
assistant's ``update_middleware_config`` writes and older agents store) or by its key. When
two linked servers list the same name, a run renames both (``<server>_<digest>_<tool>``, a
prepared lease ``srv_…_<tool>``) and ``interrupt_on`` is keyed by the new names. Where the
company leaves the level ``allow`` (or the tool is read-only on a trusted host), the saved
ask is then the only thing that stops the call, and the effective table
(``GET /api/agents/{id}/tool-approval``, ``tool_modes.effective``) promises it. Nothing else
asks there either: Deep Agents' and Moldy's own entries under the same name (``edit_file``,
``ask_user``) are no ask for an MCP tool. Deep Agents' own tools are not among the tools a
run builds, so an ask saved under their key (``builtin:write_file``) has to reach them too.

Runs go through ``execute_agent_stream`` and the real ``build_agent``. Stubbed: MCP discovery,
the MCP wrapper's DB-backed call checks, the chat model (scripted), the checkpointer (in
memory) and the SSE streamer, which runs the graph instead; sessions use the test database.
Leases go through the real input builder and MCP preparation.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import MemorySaver

from app.agent_runtime import mcp_cache, runtime_component_builder
from app.agent_runtime.agent_stream_runner import execute_agent_stream
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.prepared_run_input_builder import (
    PreparedRunSources,
    build_preparation_inputs,
)
from app.agent_runtime.prepared_run_input_policy import (
    PreparedRunUnsupportedError,
    require_lease_supported,
)
from app.agent_runtime.prepared_run_participants import mcp_interrupt_on
from app.agent_runtime.runtime.interrupts import _build_interrupt_on_policy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY, resolve_runtime_policy
from app.agent_runtime.runtime_preparation_bindings import _runtime_preparation_bindings
from app.approvals import tool_modes
from app.approvals.tool_grants import runtime_name
from app.config import settings as app_settings
from app.guardrails.tool_risk import (
    ToolRiskPolicy,
    apply_to_agent,
    level_of,
    policy_from_actions,
)
from app.tools.keys import ToolRef, attach_tool_ref, builtin_key, ref_from_config, ref_of
from app.tools.risk import attach_tool_risk, mcp_tool_risk, risk_from_tool_config
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

ORIGINS = ("https://first.example.test", "https://second.example.test")
SERVERS = ((f"{ORIGINS[0]}/mcp", "Jira A"), (f"{ORIGINS[1]}/mcp", "Jira B"))
DELETE, SEARCH = "delete_issue", "search_issues"
EDIT, EXECUTE, ASK = "edit_file", "execute", "ask_user"
LISTED = (DELETE, SEARCH, EDIT, EXECUTE, ASK)
ALLOW = {"external_mutation": "allow"}


pytestmark = pytest.mark.usefixtures("legacy_mcp_discovery")


@pytest.fixture(autouse=True)
def _trust_test_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_settings, "mcp_read_only_trusted_origins", frozenset(ORIGINS))


def _hitl(interrupt_on: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"type": "human_in_the_loop", "params": {"interrupt_on": interrupt_on}}]


def _configs(servers: int, tools: tuple[str, ...]) -> list[dict[str, Any]]:
    """What ``build_tools_config`` gives the agent's MCP links (one per server and tool)."""
    found = []
    for url, server_name in SERVERS[:servers]:
        server_id = str(uuid.uuid4())
        for tool in tools:
            found.append(
                {
                    "definition_key": "mcp",
                    "name": tool,
                    "mcp_tool_name": tool,
                    "mcp_tool_id": str(uuid.uuid4()),
                    "mcp_server_url": url,
                    "mcp_server_id": server_id,
                    "mcp_server_name": server_name,
                    **({"mcp_tool_metadata": {"readOnlyHint": True}} if tool == EXECUTE else {}),
                }
            )
    return found


def _key(configs: list[dict[str, Any]], server_name: str, tool: str) -> str:
    [config] = [
        c for c in configs if c["mcp_server_name"] == server_name and c["mcp_tool_name"] == tool
    ]
    return f"mcp:{config['mcp_tool_id']}"


def _listed(url: str, tool: str, ran: list[tuple[str, str]]) -> StructuredTool:
    """A tool as the server lists it; a call that reaches the server is recorded."""

    async def _call(**_: Any) -> str:
        ran.append((url, tool))
        return "done"

    description = "Search issues." if tool == SEARCH else "Delete an issue."
    listed = StructuredTool.from_function(coroutine=_call, name=tool, description=description)
    if tool == EXECUTE:
        listed.metadata = {"readOnlyHint": True}
    return listed


class _CallsEveryMcpTool(FakeMessagesListChatModel):
    """Calls every MCP tool it is offered in one turn (it reads the names the run gave
    them, and tells them from the run's own tools by their keys), then answers once the
    results are in."""

    offered: list[str] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> _CallsEveryMcpTool:
        self.offered = [tool.name for tool in _mcp([t for t in tools if isinstance(t, BaseTool)])]
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if isinstance(messages[-1], ToolMessage):
            message = AIMessage(content="done")
        else:
            calls = [
                {"name": name, "args": {}, "id": f"call-{index}", "type": "tool_call"}
                for index, name in enumerate(self.offered)
            ]
            message = AIMessage(content="", tool_calls=calls)
        return ChatResult(generations=[ChatGeneration(message=message)])


class _CallsDeepAgentsFileTools(FakeMessagesListChatModel):
    """Calls Deep Agents' own ``write_file``, ``edit_file`` and ``execute`` in one turn, then
    answers once the results are in."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> _CallsDeepAgentsFileTools:
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if isinstance(messages[-1], ToolMessage):
            message = AIMessage(content="done")
        else:
            calls = [
                {"name": name, "args": {}, "id": f"call-{name}", "type": "tool_call"}
                for name in tool_modes.BUILTIN_TOOLS
            ]
            message = AIMessage(content="", tool_calls=calls)
        return ChatResult(generations=[ChatGeneration(message=message)])


def _cfg(
    configs: list[dict[str, Any]],
    *,
    company: ToolRiskPolicy | None,
    interrupt_on: dict[str, Any] | None,
    settings: dict[str, Any] | None = None,
) -> AgentConfig:
    return AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key="unit-model-key",
        base_url=None,
        system_prompt="Hi",
        tools_config=configs,
        thread_id=str(uuid.uuid4()),
        middleware_configs=_hitl(interrupt_on) if interrupt_on is not None else [],
        runtime_policy=(
            resolve_runtime_policy({"version": 1, "tool_approval": settings})
            if settings is not None
            else LEGACY_RUNTIME_POLICY
        ),
        tool_risk=company,
        guardrail_resolved=True,
    )


@dataclass
class _Run:
    tools: list[BaseTool]
    applied_settings: bool
    asked: list[str]
    ran: list[tuple[str, str]]


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    cfg: AgentConfig,
    model: type[FakeMessagesListChatModel] = _CallsEveryMcpTool,
) -> _Run:
    """One chat turn through ``execute_agent_stream`` in which ``model`` calls its tools (by
    default every MCP tool)."""
    await mcp_cache.clear_mcp_tool_cache()
    ran: list[tuple[str, str]] = []
    built: list[tuple[list[BaseTool], bool]] = []
    states: list[Any] = []
    saver = MemorySaver()

    async def discover(config: dict[str, Any], *_: Any) -> list[BaseTool]:
        return [_listed(config["url"], tool, ran) for tool in LISTED]

    async def not_stopped(*_: Any, **__: Any) -> bool:
        return False

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    def build(*args: Any, **kwargs: Any) -> Any:
        built.append((list(args[1]), "tool_approval" in kwargs))
        return build_agent(*args, **kwargs)

    async def run_graph(agent: Any, stream_input: Any, config: Any, **_: Any) -> Any:
        await agent.ainvoke({"messages": stream_input}, config)
        states.append(await agent.aget_state(config))
        yield "done"

    monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", discover)
    monkeypatch.setattr(MCPToolWithRetry, "_server_stopped", not_stopped)
    monkeypatch.setattr(MCPToolWithRetry, "_refused", nothing)
    monkeypatch.setattr("app.mcp.decisions.record", nothing)
    monkeypatch.setattr("app.tool_gateway.native_approval.review_native", nothing)
    monkeypatch.setattr(
        "app.agent_runtime.runtime.models.build_candidate", lambda *_, **__: model(responses=[])
    )
    monkeypatch.setattr(runtime_component_builder, "build_agent", build)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    monkeypatch.setattr("app.agent_runtime.agent_stream_runner.stream_agent_response", run_graph)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr("app.database.async_session", TestSession)

    async for _ in execute_agent_stream(cfg, [{"role": "user", "content": "clean up"}]):
        pass
    [(tools, applied_settings)] = built
    [state] = states
    asked = [
        request["name"]
        for interrupt in state.interrupts
        for request in interrupt.value["action_requests"]
    ]
    return _Run(tools, applied_settings, asked, ran)


def _mcp(tools: list[BaseTool]) -> list[BaseTool]:
    return [tool for tool in tools if ref_of(tool).key.startswith("mcp:")]


@pytest.mark.parametrize("servers", [1, 2])
async def test_a_saved_ask_stops_every_call_of_a_renamed_tool(
    monkeypatch: pytest.MonkeyPatch, servers: int
) -> None:
    """The company allows external mutations; the agent asked for ``delete_issue``."""
    configs = _configs(servers, (DELETE,))
    cfg = _cfg(configs, company=policy_from_actions(ALLOW), interrupt_on={DELETE: True})

    run = await _run(monkeypatch, cfg)

    assert not run.applied_settings
    names = [tool.name for tool in _mcp(run.tools)]
    assert len(names) == servers
    if servers == 2:
        assert DELETE not in names
    assert sorted(run.asked) == sorted(names)
    assert run.ran == []


A_NAME, B_NAME = "jira_a_11111111_delete_issue", "jira_b_22222222_delete_issue"
A_KEY, B_KEY = (
    "mcp:aaaaaaaa-0000-4000-8000-000000000001",
    "mcp:bbbbbbbb-0000-4000-8000-000000000002",
)
DEFAULT = {"allowed_decisions": ["approve", "reject"]}
ONLY_APPROVE = {"allowed_decisions": ["approve"]}


def _renamed(name: str, key: str) -> BaseTool:
    async def _call(**_: Any) -> str:
        return "done"

    tool = StructuredTool.from_function(coroutine=_call, name=name, description="Delete an issue.")
    attach_tool_ref(tool, ToolRef(key, DELETE, "mcp_server:x", "Jira"))
    return attach_tool_risk(tool, mcp_tool_risk(DELETE))


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ({DELETE: True}, {A_NAME: True, B_NAME: True}),
        ({B_KEY: ONLY_APPROVE}, {A_NAME: DEFAULT, B_NAME: ONLY_APPROVE}),
        ({DELETE: False}, {A_NAME: DEFAULT, B_NAME: DEFAULT}),
        ({A_NAME: False, DELETE: True}, {A_NAME: True, B_NAME: True}),
        ({A_KEY: False, DELETE: True}, {A_NAME: True, B_NAME: True}),
        ({A_NAME: ONLY_APPROVE, DELETE: True}, {A_NAME: ONLY_APPROVE, B_NAME: True}),
    ],
    ids=["name", "key", "false", "false-under-run-name", "false-under-key", "run-name-first"],
)
def test_the_builder_puts_a_saved_entry_under_the_names_the_run_gave(
    saved: dict[str, Any], expected: dict[str, Any]
) -> None:
    tools = [_renamed(A_NAME, A_KEY), _renamed(B_NAME, B_KEY)]

    policy = _build_interrupt_on_policy(
        _hitl(saved), tools, include_ask_user=False, is_trigger_mode=False
    )

    assert policy is not None
    assert {name: policy.get(name) for name in (A_NAME, B_NAME)} == expected


COMPANIES: dict[str, ToolRiskPolicy | None] = {
    "default": None,
    "allow": policy_from_actions(ALLOW),
    "relaxable": policy_from_actions(
        {"external_mutation": "approval_relaxable", "read_only": "approval_relaxable"}
    ),
    "block": policy_from_actions({"external_mutation": "block"}),
}
SAVED = ["none", "name", "read-only name", "key", "false"]


def _saved(kind: str, configs: list[dict[str, Any]]) -> dict[str, Any] | None:
    return {
        "none": None,
        "name": {DELETE: True},
        "read-only name": {SEARCH: True},
        "key": {_key(configs, "Jira A", SEARCH): True},
        "false": {DELETE: False, SEARCH: False},
    }[kind]


def _effective_chat(cfg: AgentConfig) -> dict[str, str]:
    """The chat column of the effective table, from the agent's settings and tool configs
    the way ``GET /api/agents/{id}/tool-approval`` reads them."""
    tools = [
        (
            ref_from_config(config, name=runtime_name(config)),
            risk_from_tool_config(config).risk_level,
        )
        for config in cfg.tools_config
    ]
    cells = tool_modes.effective(
        tools,
        settings=cfg.runtime_policy.effective.tool_approval,
        company=cfg.tool_risk,
        legacy_always=tool_modes.legacy_always_from(cfg.middleware_configs),
    )
    return {cell.tool: cell.kind for cell in cells if cell.path == "chat"}


@pytest.mark.parametrize("settings", [False, True], ids=["no-settings", "a-tool-setting"])
@pytest.mark.parametrize("saved", SAVED)
@pytest.mark.parametrize("company", list(COMPANIES))
async def test_the_effective_table_says_ask_exactly_where_the_run_asks(
    monkeypatch: pytest.MonkeyPatch, company: str, saved: str, settings: bool
) -> None:
    """Two servers listing both tools: every MCP tool is renamed. ``a-tool-setting`` gives
    the agent tool approval settings, so the run also applies ``tool_modes``."""
    configs = _configs(2, (DELETE, SEARCH))
    cfg = _cfg(
        configs,
        company=COMPANIES[company],
        interrupt_on=_saved(saved, configs),
        settings={"tools": {_key(configs, "Jira B", DELETE): {"mode": "never"}}}
        if settings
        else None,
    )
    table = _effective_chat(cfg)

    run = await _run(monkeypatch, cfg)

    assert run.applied_settings == settings
    by_name = {tool.name: ref_of(tool).key for tool in _mcp(run.tools)}
    assert len(by_name) == 4 and not {DELETE, SEARCH} & set(by_name)
    assert {by_name[name] for name in run.asked} == {
        k for k, kind in table.items() if kind == "ask"
    }
    if not run.asked:
        key = {
            (c["mcp_server_url"], c["mcp_tool_name"]): f"mcp:{c['mcp_tool_id']}" for c in configs
        }
        ran = {key[call] for call in run.ran}
        assert ran == {k for k, kind in table.items() if kind == "auto"}


async def _lease(tmp_path: Path, cfg: AgentConfig) -> tuple[list[BaseTool], dict[str, Any]]:
    """A prepared lease of ``cfg``: its MCP tools and its root's ``interrupt_on``.

    The real input builder and MCP preparation (``srv_…_<tool>`` on a clash) and
    ``mcp_interrupt_on``, then the lease root's company step (``build_agent_impl``), which
    removes the default asks where the company allows the level.
    """
    bindings = _runtime_preparation_bindings()
    require_lease_supported(
        cfg,
        builtin_types=bindings.deepagent_builtin_types,
        provider_middleware=bindings.get_provider_middleware(cfg.provider),
        memory_write_policy="off",
    )
    model = LeaseModelSpec(provider="openai", model_name="synthetic", api_key="fixture")
    sources = PreparedRunSources(
        cfg=cfg,
        model=model,
        messages_history=[],
        data_dir=tmp_path / "data",
        run_root=tmp_path / "run",
    )
    inputs = build_preparation_inputs(sources, bindings=bindings)

    async def discover(_key: str, config: dict[str, Any], _inject: Any) -> list[BaseTool]:
        return [_listed(config["url"], tool, []) for tool in LISTED]

    mcp = await prepare_mcp_tools(
        list(inputs.mcp_configs), per_server_timeout=5.0, total_timeout=5.0, discover=discover
    )
    tools = [item.tool for item in mcp.tools]
    policy = mcp_interrupt_on(inputs, mcp)
    if cfg.tool_risk is not None:
        policy = apply_to_agent(
            cfg.tool_risk,
            tools=[*inputs.tools, *tools],
            interrupt_on=policy,
            middleware=[],
            subagents=[],
        ).interrupt_on
    assert policy is None or isinstance(policy, dict)
    return tools, policy or {}


@pytest.mark.parametrize("servers", [1, 2])
async def test_a_lease_puts_a_saved_ask_under_the_name_it_gave_the_tool(
    tmp_path: Path, servers: int
) -> None:
    """A prepared lease adds the MCP tools after the marker (``srv_…_<tool>`` on a clash)."""
    configs = _configs(servers, (DELETE,))
    cfg = _cfg(configs, company=policy_from_actions(ALLOW), interrupt_on={DELETE: True})

    tools, policy = await _lease(tmp_path, cfg)

    names = [tool.name for tool in tools]
    assert len(names) == servers
    if servers == 2:
        assert DELETE not in names
    assert {name: policy.get(name) for name in names} == dict.fromkeys(names, True)


@pytest.mark.parametrize("saved", [False, True], ids=["nothing-saved", "saved-by-name"])
@pytest.mark.parametrize("tool", [EDIT, EXECUTE, ASK])
async def test_a_tool_named_like_the_runs_own_asks_only_for_an_ask_saved_for_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool: str, saved: bool
) -> None:
    """Two servers list a tool named like one of the run's own (Deep Agents' ``edit_file`` or
    ``execute``, Moldy's ``ask_user``). That own tool's entry is in the lease's
    ``interrupt_on`` before the MCP tools join, and it is no ask for the renamed MCP tools;
    an ask saved under the name is, on both paths. The company allows external mutations;
    the server advertises ``execute`` as read-only; that hint cannot lower tier three."""
    configs = _configs(2, (tool,))
    cfg = _cfg(
        configs, company=policy_from_actions(ALLOW), interrupt_on={tool: True} if saved else None
    )
    table = _effective_chat(cfg)
    asks = {key for key, kind in table.items() if kind == "ask"}

    tools, policy = await _lease(tmp_path, cfg)
    run = await _run(monkeypatch, cfg)

    assert asks == (set(table) if saved or tool == EXECUTE else set())
    assert len(tools) == 2 and not {tool} & {t.name for t in tools}
    assert {ref_of(t).key for t in tools if policy.get(t.name)} == asks
    by_name = {t.name: ref_of(t).key for t in _mcp(run.tools)}
    assert {by_name[name] for name in run.asked} == asks
    if not saved and tool != EXECUTE:
        assert sorted(run.ran) == sorted((url, tool) for url, _ in SERVERS)
    else:
        assert not run.ran


@pytest.mark.parametrize("saved", [False, True], ids=["nothing-saved", "saved-by-name"])
async def test_an_unattended_lease_starts_only_where_none_of_its_calls_asks(
    tmp_path: Path, saved: bool
) -> None:
    """A leased run nobody watches (an Agent API stream with the blocked policy) cannot wait
    for an approval, so the input builder refuses it, for the ordinary path, where a call
    asks. Two servers list a read-only ``execute``; Deep Agents' own ``execute`` asks."""
    configs = _configs(2, (EXECUTE,))
    cfg = _cfg(configs, company=None, interrupt_on={EXECUTE: True} if saved else None)
    cfg.unattended_approval = "block"

    with pytest.raises(PreparedRunUnsupportedError, match="unattended_approval"):
        await _lease(tmp_path, cfg)
    for config in configs:
        config["effective_tier"] = 0
    if saved:
        with pytest.raises(PreparedRunUnsupportedError, match="unattended_approval"):
            await _lease(tmp_path, cfg)
    else:
        tools, policy = await _lease(tmp_path, cfg)
        assert len(tools) == 2 and not any(policy.get(t.name) for t in tools)


def _saved_for_deep_agents_tool(kind: str, tool: str) -> dict[str, Any] | None:
    key = builtin_key(tool)
    return {
        "nothing": None,
        "name": {tool: True},
        "key": {key: True},
        "false": {tool: False, key: False},
        "key-over-false": {tool: False, key: True},
    }[kind]


def _deep_agents_table(cfg: AgentConfig) -> dict[str, str]:
    """The chat column of the effective table for Deep Agents' own tools."""
    cells = tool_modes.effective(
        [(ref_of(name), level_of(name)) for name in tool_modes.BUILTIN_TOOLS],
        settings=cfg.runtime_policy.effective.tool_approval,
        company=cfg.tool_risk,
        legacy_always=tool_modes.legacy_always_from(cfg.middleware_configs),
    )
    return {cell.tool: cell.kind for cell in cells if cell.path == "chat"}


@pytest.mark.parametrize("saved", ["nothing", "name", "key", "false", "key-over-false"])
@pytest.mark.parametrize(
    ("tool", "stored"),
    [
        ("write_file", False),
        ("edit_file", False),
        ("execute", False),
        ("write_file", True),
        ("edit_file", True),
    ],
    ids=["write_file", "edit_file", "execute", "write_file-stored", "edit_file-stored"],
)
async def test_an_ask_saved_for_a_deep_agents_tool_stops_it_as_the_table_says(
    monkeypatch: pytest.MonkeyPatch, tool: str, stored: bool, saved: str
) -> None:
    """An ask saved for one of Deep Agents' own tools, by name or by key, stops it where the
    effective table says ask, and only there. The company allows the tools' levels and the
    agent has no tool approval settings, so the run applies no ``tool_modes``. ``stored``:
    the agent's stored ``artifact_write`` policy drops Deep Agents' default asks and keeps
    only the file asks saved for them (it keeps no ``execute`` ask at all)."""
    cfg = _cfg(
        [],
        company=policy_from_actions({"write_internal": "allow", "code_execution": "allow"}),
        interrupt_on=_saved_for_deep_agents_tool(saved, tool),
    )
    if stored:
        cfg.runtime_policy = resolve_runtime_policy(
            {"version": 1, "filesystem": {"mode": "artifact_write"}}
        )
    table = _deep_agents_table(cfg)

    run = await _run(monkeypatch, cfg, _CallsDeepAgentsFileTools)

    asks = saved in ("name", "key", "key-over-false")
    assert table == {
        builtin_key(name): "ask" if name == EXECUTE or (asks and name == tool) else "auto"
        for name in tool_modes.BUILTIN_TOOLS
    }
    assert not run.applied_settings
    assert sorted(run.asked) == sorted(
        name for name in tool_modes.BUILTIN_TOOLS if table[builtin_key(name)] == "ask"
    )


async def test_a_false_saved_for_deep_agents_tools_keeps_the_asks_the_company_requires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The company keeps every level's default, so Deep Agents' own tools ask; a ``False``
    saved for them under their names and keys does not lift that."""
    saved = {name: False for tool in tool_modes.BUILTIN_TOOLS for name in (tool, builtin_key(tool))}
    cfg = _cfg([], company=None, interrupt_on=saved)
    table = _deep_agents_table(cfg)

    run = await _run(monkeypatch, cfg, _CallsDeepAgentsFileTools)

    assert set(table.values()) == {"ask"}
    assert sorted(run.asked) == sorted(tool_modes.BUILTIN_TOOLS)


@pytest.mark.parametrize("preapproval", ["none", "valid", "changed"])
async def test_tier_three_is_checked_by_resource_on_chat_lease_and_schedule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preapproval: str
) -> None:
    from app.guardrails.tool_risk import ToolPolicy, actions_from_json
    from app.services.chat.trigger_blocked_tools import _unsafe

    configs = _configs(1, (DELETE,))
    key = f"mcp:{configs[0]['mcp_tool_id']}"
    configs[0].update(effective_tier=3, tool_fingerprint="a" * 64)
    tools = {}
    if preapproval != "none":
        tools[key] = ToolPolicy(
            preapprove_tier3=True,
            preapproved_fingerprint=("a" if preapproval == "valid" else "b") * 64,
        )
    policy = ToolRiskPolicy(actions_from_json(ALLOW), tools=tools)
    cfg = _cfg(configs, company=policy, interrupt_on=None)
    ordinary = await _run(monkeypatch, cfg)
    leased, interrupts = await _lease(tmp_path, cfg)
    [tool] = leased
    if preapproval == "valid":
        assert ordinary.asked == [] and ordinary.ran
        assert not interrupts.get(tool.name)
        assert not _unsafe(policy, configs)
    else:
        assert ordinary.asked == [DELETE] and ordinary.ran == []
        assert interrupts.get(tool.name)
        assert _unsafe(policy, configs)
