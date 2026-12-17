import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.agent_runtime.basic_tools import Basis, basic_tools_scope, calculate, calendar_range
from app.agent_runtime.runtime.prompts import _system_prompt_with_temporal_context
from app.agent_runtime.tool_factory import create_builtin_tool
from app.config import settings
from app.services import conversation_run_queue_service as queue
from tests.execution_contract.test_chat import CTX, submit
from tests.integration._seed import seed_conversation_with_agent


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("0.1 + 0.2", "0.3"),
        ("15%", "0.15"),
        ("(12000−10000)÷10000×100", "20"),
        ("1/0", "division_by_zero"),
        ("1e9", "invalid_expression"),
        ("__import__('os')", "invalid_expression"),
        ("(" * 17 + "5" + ")" * 17, "invalid_expression"),
        ("3" * 35, "precision_limit"),
        ("", "invalid_expression"),
    ],
)
def test_calc(expr, expected):
    assert list(calculate(expr).values()) == [expected]
    assert calculate("2.5", 0, "half_even") == {"result": "2"}
    assert calculate("2.5", 0) == {"result": "3"}


@pytest.mark.parametrize(("month", "day", "hours"), [(3, 10, 23), (11, 3, 25)])
def test_local_days(month, day, hours):
    basis = Basis(uuid4(), datetime(2024, month, day, 12, tzinfo=UTC), "America/New_York")
    result = calendar_range(basis, "오늘")
    delta = datetime.fromisoformat(result["end_exclusive"]) - datetime.fromisoformat(
        result["start_inclusive"]
    )
    assert delta.total_seconds() == hours * 3600
    assert calendar_range(basis, "오늘") == result
    assert calendar_range(basis, "오늘 아니면 내일")["error"] == "clarification_required"


async def test_schema_and_time():
    with basic_tools_scope(
        {"basic_tools_v2": [str(uuid4()), "2024-02-29T14:59:00+00:00", "Asia/Seoul"]}
    ):
        tool = create_builtin_tool("builtin:resolve_relative_date")
        assert tool and set(tool.args) == {"expression"}
        assert json.loads(await tool.ainvoke({"expression": "내일"}))["start_date"] == "2024-03-01"
        assert (
            json.loads(await tool.ainvoke({"expression": "지난주"}))["start_date"] == "2024-02-19"
        )
        assert json.loads(await tool.ainvoke({"expression": "이번 달"}))["end_date"] == "2024-02-29"
        with pytest.raises(ValidationError):
            await tool.ainvoke({"expression": "내일", "timezone": "UTC"})
        assert "2024" not in _system_prompt_with_temporal_context("test")
        assert create_builtin_tool("builtin:calculator")
    old = create_builtin_tool("builtin:resolve_relative_date")
    assert old and "reference_date" in old.args and "timezone" in old.args
    assert not create_builtin_tool("builtin:calculator")


async def test_queue_pins_version_at_acceptance(db, monkeypatch):
    cid = await seed_conversation_with_agent()
    monkeypatch.setattr(settings, "basic_tools_v2", True)
    item = await submit(db, cid)
    await db.commit()
    monkeypatch.setattr(settings, "basic_tools_v2", False)
    bound = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert bound and (bound.run.metadata_json or {})["basic_tools_v2"][0] == str(
        item.execution_request_id
    )


async def test_calendar_survives_calculator_rollback(db, monkeypatch):
    from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
    from app.agent_runtime.runtime_agent_preparation import _append_temporal_tools

    cid = await seed_conversation_with_agent()
    monkeypatch.setattr(settings, "basic_tools_v2", True)
    monkeypatch.setattr(settings, "calculator_disabled", True)
    await submit(db, cid)
    await db.commit()
    monkeypatch.setattr(settings, "calculator_disabled", False)
    bound = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert bound
    with basic_tools_scope(bound.run.metadata_json):
        tools = []
        _append_temporal_tools(tools)
        prepared = prepared_tool_set(
            [], create_tool=lambda _: None, allow_mcp=False, stored_policy=False
        )
        assert (
            {tool.name for tool in tools}
            == prepared.names
            == {"current_datetime", "resolve_relative_date"}
        )
        assert not create_builtin_tool("builtin:calculator")
        date_tool = create_builtin_tool("builtin:resolve_relative_date")
        assert date_tool and set(date_tool.args) == {"expression"}


async def test_saved_workflow_clock_keeps_original_schema_and_zone_inside_new_chat():
    from app.workflows.definition import ToolNode
    from app.workflows.node_steps import run_tool_node

    node = ToolNode.model_validate({"id": "now", "type": "tool", "tool": "current_datetime"})
    original = node.model_dump_json()
    with basic_tools_scope(
        {"basic_tools_v2": [str(uuid4()), "2026-12-01T00:00:00+00:00", "Pacific/Auckland"]}
    ):
        result = await run_tool_node(node, {})
        assert result.output
        assert json.loads(result.output["result"])["timezone"] == "Asia/Seoul"
        direct = create_builtin_tool("builtin:current_datetime")
        assert direct and json.loads(await direct.ainvoke({}))["timezone"] == "Pacific/Auckland"
    assert node.model_dump_json() == original


def test_rolling_week_and_previous_calendar_week_differ_over_dst():
    basis = Basis(uuid4(), datetime(2024, 3, 13, 13, 15, tzinfo=UTC), "America/New_York")
    rolling = calendar_range(basis, "최근 7일")
    assert rolling["start_inclusive"] == "2024-03-06T13:15:00+00:00"
    assert rolling["end_exclusive"] == basis.accepted.isoformat()
    previous = calendar_range(basis, "지난주")
    assert previous["start_inclusive"] == "2024-03-04T05:00:00+00:00"
    assert previous["end_exclusive"] == "2024-03-11T04:00:00+00:00"
    assert previous["period_id"] != rolling["period_id"]
    assert (
        calendar_range(Basis(uuid4(), basis.accepted, basis.zone), "지난주")["period_id"]
        != previous["period_id"]
    )


async def test_previous_date_approval_survives_new_tool_registration():
    from app.approvals.service import args_digest, digest

    arguments = {
        "expression": "내일",
        "reference_date": "2024-02-28",
        "timezone": "America/New_York",
    }
    approval = {"action_requests": [{"name": "resolve_relative_date", "args": arguments}]}
    original = digest([["resolve_relative_date", arguments]])
    assert args_digest(approval) == original
    legacy = create_builtin_tool("builtin:resolve_relative_date")
    with basic_tools_scope(
        {"basic_tools_v2": [str(uuid4()), "2026-12-17T00:00:00+00:00", "Asia/Seoul"]}
    ):
        current = create_builtin_tool("builtin:resolve_relative_date")
        assert current and legacy
        for key in ("reference_date", "timezone", "period_id"):
            with pytest.raises(ValidationError):
                await current.ainvoke({"expression": "내일", key: "2024-02-28"})
        resumed = json.loads(await legacy.ainvoke(arguments))
        assert resumed["start_date"] == "2024-02-29"
        assert resumed["timezone"] == "America/New_York"
        assert "period_id" not in resumed
        assert args_digest(approval) == original
