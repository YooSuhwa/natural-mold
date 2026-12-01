"""A saved approval ask still stops an MCP tool the run renamed.

A ``human_in_the_loop`` entry names a tool the way it was saved: by its name (what the
assistant's ``update_middleware_config`` writes and older agents store) or by its key. When
two linked servers list the same name, a run renames both (``<server>_<digest>_<tool>``, a
prepared lease ``srv_…_<tool>``) and ``interrupt_on`` is keyed by the new names. Where the
company leaves the level ``allow`` (or the tool is read-only on a trusted host), the saved
ask is then the only thing that stops the call, and the effective table
(``GET /api/agents/{id}/tool-approval``, ``tool_modes.effective``) promises it.

Runs go through ``execute_agent_stream`` and the real ``build_agent``. Stubbed: MCP discovery,
the MCP wrapper's DB-backed call checks, the chat model (scripted), the checkpointer (in
memory) and the SSE streamer, which runs the graph instead; sessions use the test database.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import MemorySaver

from app.agent_runtime import mcp_cache, runtime_component_builder
from app.agent_runtime.agent_stream_runner import execute_agent_stream
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.prepared_run_input_builder import _interrupts
from app.agent_runtime.prepared_run_participants import mcp_interrupt_on
from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
from app.agent_runtime.runtime.interrupts import _build_interrupt_on_policy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY, resolve_runtime_policy
from app.approvals import tool_modes
from app.approvals.tool_grants import runtime_name
from app.guardrails.tool_risk import ToolRiskPolicy, apply_to_agent, policy_from_actions
from app.tools.keys import ToolRef, attach_tool_ref, ref_from_config, ref_of
from app.tools.risk import attach_tool_risk, mcp_tool_risk, risk_from_tool_config
from tests.authz.prepared_materialization_testkit import inputs
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

# Two servers on hosts ``app.tools.risk`` trusts for read-only tools, both listing both tools.
SERVERS = (("http://localhost:18001/mcp", "Jira A"), ("http://localhost:18002/mcp", "Jira B"))
DELETE, SEARCH = "delete_issue", "search_issues"  # external mutation; read-only (name prefix)
ALLOW = {"external_mutation": "allow"}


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
    return StructuredTool.from_function(coroutine=_call, name=tool, description=description)


class _CallsEveryMcpTool(FakeMessagesListChatModel):
    """Calls every MCP tool it is offered in one turn (it reads the names the run gave
    them), then answers once the results are in."""

    offered: list[str] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> _CallsEveryMcpTool:
        self.offered = [str(getattr(t, "name", None) or t.get("name")) for t in tools]
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if isinstance(messages[-1], ToolMessage):
            message = AIMessage(content="done")
        else:
            calls = [
                {"name": name, "args": {}, "id": f"call-{index}", "type": "tool_call"}
                for index, name in enumerate(self.offered)
                if name.endswith((DELETE, SEARCH))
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
        api_key=None,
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
    tools: list[BaseTool]  # what the run's preparation handed ``build_agent``
    applied_settings: bool  # it also handed it the tool approval plan (``tool_modes.apply``)
    asked: list[str]  # the calls its approval interrupt holds
    ran: list[tuple[str, str]]  # the calls that reached a server


async def _run(monkeypatch: pytest.MonkeyPatch, cfg: AgentConfig) -> _Run:
    """One chat turn through ``execute_agent_stream`` in which the model calls every MCP tool."""
    await mcp_cache.clear_mcp_tool_cache()
    ran: list[tuple[str, str]] = []
    built: list[tuple[list[BaseTool], bool]] = []
    states: list[Any] = []
    saver = MemorySaver()

    async def discover(config: dict[str, Any], *_: Any) -> list[BaseTool]:
        return [_listed(config["url"], tool, ran) for tool in (DELETE, SEARCH)]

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
    monkeypatch.setattr(mcp_cache.decisions, "record", nothing)
    monkeypatch.setattr(
        runtime_component_builder,
        "create_chat_model",
        lambda *_, **__: _CallsEveryMcpTool(responses=[]),
    )
    monkeypatch.setattr(runtime_component_builder, "build_agent", build)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    monkeypatch.setattr("app.agent_runtime.agent_stream_runner.stream_agent_response", run_graph)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr("app.database.async_session", TestSession)  # auto-allowed call audits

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

    assert not run.applied_settings  # the agent's ask is all that reaches the run
    names = [tool.name for tool in _mcp(run.tools)]
    assert len(names) == servers
    if servers == 2:
        assert DELETE not in names  # both were renamed: the saved name matches neither
    assert sorted(run.asked) == sorted(names)
    assert run.ran == []


A_NAME, B_NAME = "jira_a_11111111_delete_issue", "jira_b_22222222_delete_issue"
A_KEY, B_KEY = (
    "mcp:aaaaaaaa-0000-4000-8000-000000000001",
    "mcp:bbbbbbbb-0000-4000-8000-000000000002",
)
DEFAULT = {"allowed_decisions": ["approve", "reject"]}  # what an MCP mutation asks on its own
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
        # A ``False`` never drops the ask the tool requires...
        ({DELETE: False}, {A_NAME: DEFAULT, B_NAME: DEFAULT}),
        # ...nor cancels an ask saved under another of the tool's names.
        ({A_NAME: False, DELETE: True}, {A_NAME: True, B_NAME: True}),
        ({A_KEY: False, DELETE: True}, {A_NAME: True, B_NAME: True}),
        # The entry under the name the run calls the tool by keeps winning.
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
    "default": None,  # read-only runs; every other level asks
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
    assert len(by_name) == 4 and not {DELETE, SEARCH} & set(by_name)  # all renamed
    assert {by_name[name] for name in run.asked} == {
        k for k, kind in table.items() if kind == "ask"
    }
    if not run.asked:  # nothing stopped the turn: every tool the company did not hide ran
        key = {
            (c["mcp_server_url"], c["mcp_tool_name"]): f"mcp:{c['mcp_tool_id']}" for c in configs
        }
        ran = {key[call] for call in run.ran}
        assert ran == {k for k, kind in table.items() if kind == "auto"}


@pytest.mark.parametrize("servers", [1, 2])
async def test_a_lease_puts_a_saved_ask_under_the_name_it_gave_the_tool(
    tmp_path: Path, servers: int
) -> None:
    """A prepared lease adds the MCP tools after the marker (``srv_…_<tool>`` on a clash)."""
    configs = _configs(servers, (DELETE,))
    root = prepared_tool_set(
        configs, create_tool=lambda _: None, allow_mcp=True, stored_policy=False
    )
    saved = _interrupts(
        _hitl({DELETE: True}),
        root,
        trigger=False,
        stored=False,
        bindings=SimpleNamespace(build_interrupt_on_policy=_build_interrupt_on_policy),
    )

    async def discover(_key: str, config: dict[str, Any], _inject: Any) -> list[BaseTool]:
        return [_listed(config["url"], DELETE, [])]

    mcp = await prepare_mcp_tools(
        list(root.mcp_configs), per_server_timeout=5.0, total_timeout=5.0, discover=discover
    )
    tools = [item.tool for item in mcp.tools]
    policy = mcp_interrupt_on(inputs(tmp_path, interrupt_on=saved, mcp_interrupts=True), mcp)
    company = policy_from_actions(ALLOW)
    assert company is not None
    # The lease root's company step (``build_agent_impl``) removes the default asks.
    settled = apply_to_agent(
        company, tools=tools, interrupt_on=policy, middleware=[], subagents=[]
    ).interrupt_on

    names = [tool.name for tool in tools]
    assert len(names) == servers
    if servers == 2:
        assert DELETE not in names
    assert isinstance(settled, dict)
    assert {name: settled.get(name) for name in names} == dict.fromkeys(names, True)
