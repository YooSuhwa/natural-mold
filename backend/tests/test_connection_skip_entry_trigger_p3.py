"""Tool connection card, step 1-1, trigger entry point: a scheduled run starts without its
optional tool whose connection is missing and keeps it on the run
(``metadata_json["connection_skipped"]``).

Drives ``execute_trigger`` with real tool resolution; only the model call is stubbed.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.trigger_executor import execute_trigger
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation_run import ConversationRun
from app.models.tool import AgentToolLink
from tests.authz.d04_support import add_tool
from tests.authz.e01_support import add_agent, seed
from tests.authz.f05_support import CALLER, per_user_tool
from tests.authz.g01_support import enforce, runnable
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TestSession

ME = f"user:{CALLER}"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


async def test_a_trigger_run_starts_without_the_optional_tool_and_records_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    agent = await add_agent(db, owner=CALLER)
    # A required tool of the trigger owner's that needs no connection: the run keeps it.
    kept = await add_tool(db, owner=CALLER)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=kept.id, required=True))
    # An optional per-user tool with no binding: the run starts without it.
    optional = await per_user_tool(db, agent, owner=CALLER)
    trigger = AgentTrigger(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_id=agent.id,
        user_id=CALLER,
        trigger_type="interval",
        schedule_config={"interval_minutes": 10},
        input_message="go",
        status="active",
        run_count=0,
    )
    db.add(trigger)
    await db.commit()
    enforce(monkeypatch, *runnable(agent, account=CALLER), (ME, "can_use", f"tool:{optional.id}"))

    invoke = AsyncMock(return_value="done")
    with (
        patch("app.agent_runtime.trigger_executor.execute_agent_invoke", invoke),
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
    ):
        await execute_trigger(str(trigger.id))

    invoke.assert_awaited_once()
    [config] = [call.args[0] for call in invoke.await_args_list]
    assert {str(item["tool_id"]) for item in config.tools_config} == {str(kept.id)}
    async with TestSession() as fresh:
        [trigger_run] = list(
            await fresh.scalars(
                select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger.id)
            )
        )
        assert (trigger_run.status, trigger_run.reason_code) == ("success", None)
        [run] = list(
            await fresh.scalars(
                select(ConversationRun).where(
                    ConversationRun.conversation_id == trigger_run.conversation_id
                )
            )
        )
    [item] = (run.metadata_json or {})[requirements.SKIPPED_KEY]
    assert (item["reason"], item["required"]) == ("missing", False)
    assert item["resource"]["id"] == str(optional.id)
