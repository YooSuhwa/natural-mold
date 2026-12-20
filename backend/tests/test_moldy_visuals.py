import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.agent_runtime.ui_data_projection import ui_data_from_tool_result
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.conversation_run import ConversationRun
from app.models.organization import Organization
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_platform import root_tools
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

NAME = "moldy_visualize"
POINTS = [
    {"label": "첫째 주", "value": 0},
    {"label": "둘째 주", "value": -12.75},
    {"label": "셋째 주", "value": 376},
]


def project(result):
    return ui_data_from_tool_result(NAME, result, tool_call_id="ref-3")


async def test_numeric_chart_and_table_follow_the_active_lease(db, main_run, configured):
    assert NAME not in root_tools(main=False).names
    assert NAME not in root_tools(current=False).names
    tool = next(t for t in root_tools().tools if t.name == NAME)
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    req = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="chart",
        ),
    )
    run = await db.get_one(ConversationRun, req.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-chart")
    fence = claim_run_owner(run, "moldy-eg-e-chart")
    org = await db.get_one(Organization, TEST_ORG_ID)
    await db.commit()
    args = {"title": "매출 증감", "category": "기간", "unit": "원", "points": POINTS}
    with run_fence_scope(fence):
        for kind in ["line", "bar", "table"]:
            raw = await tool.ainvoke({"kind": kind, **args})
            (event,) = project(raw)
            assert event["tool_call_id"] == "ref-3"
            props = event["props"]
            assert props["title"] == args["title"]
            if kind == "table":
                assert event["type"] == "data_table"
                assert props["rows"] == POINTS
                assert [col["header"] for col in props["columns"]] == ["기간", "원"]
            else:
                assert event["type"] == "chart"
                assert props["chartType"] == kind
                assert props["series"] == POINTS
                assert props["yLabel"] == "원"
        for unsafe in ["7", True, 2**53, float("nan"), float("inf")]:
            with pytest.raises(ValidationError):
                await tool.ainvoke(
                    {"kind": "bar", **args, "points": [{"label": "A", "value": unsafe}]}
                )
        org.settings = with_feature(org.settings, MOLDY_MAIN, False)
        await db.commit()
        assert not project(await tool.ainvoke({"kind": "bar", **args}))


def test_wrong_tool_or_unexpected_props_never_render():
    assert not project(json.dumps({"ui_type": "terminal", "lines": "hidden"}))
    assert not project(
        json.dumps(
            {
                "kind": "line",
                "title": "T",
                "unit": "U",
                "category": "C",
                "points": POINTS,
                "foreign_id": "unexpected",
            }
        )
    )
    assert not ui_data_from_tool_result(
        "other",
        json.dumps({"kind": "line", "title": "T", "unit": "U", "category": "C", "points": POINTS}),
        tool_call_id="x",
    )
