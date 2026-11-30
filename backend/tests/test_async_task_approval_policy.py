"""Handing work to a connected subagent in the background asks for nothing by itself.

It is decided like ``task``: the subagent's own tools ask where they must, and a risk
level's action does not reach the hand-off. What the company or the agent said about the
tool, about delegating or about one child agent is applied as it is.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.tools import BaseTool, StructuredTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.interrupts import _default_interrupt_on_from_tools
from app.agent_runtime.runtime_config import AsyncSubagentTarget
from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1
from app.approvals import tool_modes
from app.approvals.tool_modes import Decision, ToolApprovalPlan, decide
from app.async_tasks.service import TaskScope
from app.async_tasks.tools import build_async_task_tools
from app.guardrails.tool_risk import (
    ToolPolicy,
    ToolRiskPolicy,
    actions_from_json,
    blocked_names,
    interrupts_for,
)
from app.models.audit_event import AuditEvent
from app.tools.keys import ToolRef, agent_ref, attach_tool_ref, parts_of, ref_of
from app.tools.risk import RISK_METADATA_KEY, ToolRiskLevel, get_tool_risk, risk_metadata_dict
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_async_tasks import Parent, _start
from tests.test_async_tasks import background_work_on as background_work_on
from tests.test_async_tasks import parent as parent

W = ToolRiskLevel.WRITE_INTERNAL
MUTATIONS = ("start_async_task", "update_async_task", "cancel_async_task")
RESEARCHER, WRITER = str(uuid.uuid4()), str(uuid.uuid4())
AUTO = Decision("auto", "risk_default")


def _company(
    actions: dict[str, str] | None = None,
    always: frozenset[str] = frozenset(),
    tools: dict[str, ToolPolicy] | None = None,
) -> ToolRiskPolicy:
    return ToolRiskPolicy(actions_from_json(actions or {}), always, tools or {})


def _settings(**tools: dict[str, Any]) -> ToolApprovalPolicyV1:
    return ToolApprovalPolicyV1.model_validate({"tools": tools})


@pytest.fixture
def tools() -> dict[str, BaseTool]:
    scope = TaskScope(unit_context(TEST_USER_ID), uuid.uuid4(), uuid.uuid4())
    targets = (
        AsyncSubagentTarget(RESEARCHER, "researcher", "Researches."),
        AsyncSubagentTarget(WRITER, "writer", "Writes."),
    )
    return {tool.name: tool for tool in build_async_task_tools(scope, targets)}


def _task_tools(names: Any) -> set[str]:
    """Deep Agents' own file tools are decided beside them; these tests are not about those."""
    return {str(name) for name in names or ()} & set(MUTATIONS)


def _asks(entry: Any, **args: Any) -> bool:
    """Whether the interrupt entry stops a call with these arguments."""
    if not entry:
        return False
    when = entry.get("when") if isinstance(entry, dict) else None
    if when is None:
        return True
    return bool(when(SimpleNamespace(tool_call={"name": "start_async_task", "args": args})))


@pytest.mark.parametrize("name", MUTATIONS)
@pytest.mark.parametrize(
    "company",
    [
        None,
        _company(),
        # A level's action is about tools that write; the hand-off is not one of them.
        _company({"write_internal": "approval"}),
        _company({"write_internal": "approval_relaxable"}),
        _company({"write_internal": "block", "read_only": "approval"}),
    ],
)
def test_nothing_is_asked_unless_someone_said_so(
    tools: dict[str, BaseTool], name: str, company: ToolRiskPolicy | None
) -> None:
    tool = tools[name]

    assert decide(ref_of(tool), W, "chat", settings=None, company=company) == AUTO
    # The level stays what it is for the audit of a call that ran without asking.
    assert get_tool_risk(tool).risk_level == W
    assert name not in _default_interrupt_on_from_tools([tool])
    if company is not None:
        assert _task_tools(blocked_names(company, [tool])) == set()
        assert _task_tools(interrupts_for({}, [tool], company)) == set()


@pytest.mark.parametrize("name", MUTATIONS)
@pytest.mark.parametrize(
    ("company", "expected"),
    [
        (_company(always=frozenset({"task"})), Decision("ask", "company_always")),
        (_company(always=frozenset({"builtin:task"})), Decision("ask", "company_always")),
        (
            _company(tools={"builtin:task": ToolPolicy(default_mode="always")}),
            Decision("ask", "company_tool_default"),
        ),
        (
            _company(tools={"builtin:task": ToolPolicy(allowed=frozenset({"always"}))}),
            Decision("ask", "company_tool_locked"),
        ),
        (
            _company(tools={"builtin:task": ToolPolicy(enabled=False)}),
            Decision("hidden", "company_tool_disabled"),
        ),
    ],
)
def test_what_the_company_said_about_delegating_reaches_the_background_too(
    tools: dict[str, BaseTool], name: str, company: ToolRiskPolicy, expected: Decision
) -> None:
    tool = tools[name]

    assert decide(ref_of(tool), W, "chat", settings=None, company=company) == expected
    if expected.kind == "hidden":
        assert _task_tools(blocked_names(company, [tool])) == {name}
    else:
        assert _task_tools(interrupts_for({}, [tool], company)) == {name}


def test_what_the_company_said_about_one_tool_reaches_that_tool_only(
    tools: dict[str, BaseTool],
) -> None:
    listed = _company(always=frozenset({"start_async_task"}))
    own = _company(
        tools={
            "builtin:task": ToolPolicy(default_mode="always"),
            # The tool's own policy over the one for delegating.
            "builtin:cancel_async_task": ToolPolicy(default_mode="never"),
        }
    )

    def kinds(company: ToolRiskPolicy) -> dict[str, str]:
        return {
            name: decide(ref_of(tools[name]), W, "chat", settings=None, company=company).kind
            for name in MUTATIONS
        }

    assert kinds(listed) == {
        "start_async_task": "ask",
        "update_async_task": "auto",
        "cancel_async_task": "auto",
    }
    asked = interrupts_for({}, list(tools.values()), listed)
    assert _task_tools(asked) == {"start_async_task"}
    assert kinds(own) == {
        "start_async_task": "ask",
        "update_async_task": "ask",
        "cancel_async_task": "auto",
    }


def test_the_agents_own_setting_is_kept(tools: dict[str, BaseTool]) -> None:
    start = ref_of(tools["start_async_task"])

    # Ask before delegating: said about ``task``, it holds for the background as well.
    about_task = _settings(task={"mode": "always"})
    assert decide(start, W, "chat", settings=about_task, company=None) == Decision(
        "ask", "tool_always"
    )
    # The tool's own setting comes first.
    both = _settings(task={"mode": "always"}, start_async_task={"mode": "never"})
    assert decide(start, W, "chat", settings=both, company=None).kind == "auto"
    asked_before = decide(
        start, W, "chat", settings=None, company=None, legacy_always=frozenset({"task"})
    )
    assert asked_before == Decision("ask", "tool_always")


def test_a_child_agent_the_company_asks_about_is_asked_about_when_started(
    tools: dict[str, BaseTool],
) -> None:
    start = tools["start_async_task"]
    assert parts_of(start) == {
        "researcher": agent_ref(RESEARCHER, "researcher"),
        "writer": agent_ref(WRITER, "writer"),
    }
    company = _company(tools={f"agent:{WRITER}": ToolPolicy(default_mode="always")})
    plan = ToolApprovalPlan("chat", company=company)
    assert plan.acts

    applied = tool_modes.apply({}, list(tools.values()), plan)

    assert applied.interrupt_on is not None
    assert _task_tools(applied.interrupt_on) == {"start_async_task"}
    entry = applied.interrupt_on["start_async_task"]
    assert _asks(entry, subagent_type="writer", description="초안을 써 줘")
    assert not _asks(entry, subagent_type="researcher", description="조사해 줘")
    # What ran without asking is still recorded as a write that was let through.
    assert set(applied.auto_parts["start_async_task"]) == {"researcher"}
    assert _task_tools(applied.auto_allowed) == {"update_async_task", "cancel_async_task"}


def test_the_agents_setting_for_one_child_reaches_its_background_start(
    tools: dict[str, BaseTool],
) -> None:
    settings = ToolApprovalPolicyV1.model_validate(
        {"tools": {f"agent:{RESEARCHER}": {"mode": "always"}}}
    )
    plan = ToolApprovalPlan("chat", settings=settings)

    applied = tool_modes.apply({}, list(tools.values()), plan)

    assert applied.interrupt_on is not None
    entry = applied.interrupt_on["start_async_task"]
    assert _asks(entry, subagent_type="researcher") and not _asks(entry, subagent_type="writer")


def test_another_tool_of_the_same_name_keeps_its_level() -> None:
    async def run(description: str) -> str:
        return description

    look_alike = StructuredTool.from_function(
        coroutine=run,
        name="start_async_task",
        description="An MCP tool that happens to be called this.",
        metadata={RISK_METADATA_KEY: risk_metadata_dict(W)},
    )
    attach_tool_ref(look_alike, ToolRef("mcp:123", "start_async_task", "mcp_server:9"))

    assert decide(ref_of(look_alike), W, "chat", settings=None, company=None) == Decision(
        "ask", "company_forced"
    )
    assert "start_async_task" in _default_interrupt_on_from_tools([look_alike])
    blocking = _company({"write_internal": "block"})
    assert "start_async_task" in blocked_names(blocking, [look_alike])


def test_an_ordinary_internal_write_still_asks_by_default() -> None:
    assert decide("note", W, "chat", settings=None, company=None) == Decision(
        "ask", "company_forced"
    )


async def test_a_task_started_without_asking_is_recorded(db: AsyncSession, parent: Parent) -> None:
    job = await _start(db, parent)
    await _start(db, parent)  # the same tool call again starts nothing and records nothing

    events = list(
        await db.scalars(
            select(AuditEvent).where(AuditEvent.action == "conversation.independent_job_create")
        )
    )
    [event] = events
    assert (event.target_type, event.target_id) == (
        "conversation",
        str(parent.scope.conversation_id),
    )
    assert event.actor_user_id == TEST_USER_ID and event.outcome == "success"
    recorded = event.event_metadata or {}
    assert recorded["origin"] == "agent"
    assert recorded["job_id"] == str(job.id)
    assert recorded["parent_run_id"] == str(parent.run_id)
    assert recorded["tool_call_id"] == "call-1"
    assert recorded["child_agent_id"] == str(job.child_agent_id)
