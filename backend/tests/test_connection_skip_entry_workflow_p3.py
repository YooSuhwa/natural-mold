"""Tool connection card, step 1-1, workflow path: an agent step starts without its optional
tool whose connection is missing and keeps it on the step's run
(``metadata_json["connection_skipped"]``).

The step is prepared and executed for real (config build, tool resolution, acceptance,
durable ownership); only the model call is replaced.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.agent_invoke_runner import StructuredInvokeResult
from app.agent_runtime.structured_output import StructuredOutcome
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.models.conversation_run import ConversationRun
from app.models.tool import AgentToolLink
from app.models.workflow import WorkflowStepRun
from app.workflows import agent_step
from tests.authz.d04_support import add_tool
from tests.authz.e01_support import seed
from tests.authz.f05_support import CALLER, per_user_tool, shared_agent
from tests.authz.g01_support import enforce, runnable
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TestSession

ME = f"user:{CALLER}"
SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
}


async def test_a_workflow_step_starts_without_the_optional_tool_and_records_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(db)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    agent = await shared_agent(db)
    kept = await add_tool(db, owner=CALLER)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=kept.id, required=True))
    await db.commit()
    optional = await per_user_tool(db, agent)
    enforce(monkeypatch, *runnable(agent), (ME, "can_use", f"tool:{optional.id}"))

    seen: list[Any] = []

    async def model(cfg: Any, messages: list[dict[str, Any]], **_: Any) -> Any:
        seen.append(cfg)
        return StructuredInvokeResult("", StructuredOutcome("ok", {"answer": "done"}))

    monkeypatch.setattr(agent_step, "execute_agent_invoke_structured", model)

    context = unit_context(CALLER)
    step = WorkflowStepRun(
        run_id=uuid.uuid4(),
        user_id=CALLER,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        position=0,
        node_id="classify",
        node_type="agent",
        status="running",
        agent_id=agent.id,
    )
    db.add(step)
    await db.commit()
    prepared = await agent_step.prepare(
        db,
        context,
        step,
        agent_step.StepAgent(agent_id=str(agent.id), output_schema=SCHEMA),
        prompt="hello",
        title="step",
    )
    assert isinstance(prepared, agent_step.PreparedStep), prepared
    await db.commit()

    outcome = await agent_step.execute(context, step, prepared)

    assert outcome == agent_step.StepOutcome("completed", output={"answer": "done"})
    [cfg] = seen
    assert {str(config["tool_id"]) for config in cfg.tools_config} == {str(kept.id)}
    async with TestSession() as fresh:
        stored = await fresh.get(ConversationRun, prepared.run_id)
        assert stored is not None and stored.status == "completed"
        [item] = (stored.metadata_json or {})[requirements.SKIPPED_KEY]
    assert (item["reason"], item["required"]) == ("missing", False)
    assert item["resource"]["id"] == str(optional.id)
