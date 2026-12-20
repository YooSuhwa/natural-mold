"""A workflow step preserves the reason a real, guarded agent stopped mid-graph."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import agent_stream_runner
from app.agent_runtime.runtime import usage_guard
from app.agent_runtime.runtime_config import AgentConfig
from app.hooks import HookRegistry, SpendHook
from app.hooks.builtin import spend_hook
from app.models.daily_spend_user import DailySpendUser
from app.models.notification import Notification
from app.models.organization import OrganizationMember
from app.models.spend_event import SpendEvent
from app.services.spend_writer import DailySpendUpdateQueue
from app.tenancy.limits import admit_run
from tests.authz.h03_support import TEST_ORG_ID, TEST_USER_ID
from tests.authz.h06_support import attribution, fresh_limits, spend
from tests.authz.test_h06_in_run_stop import FakeToolBindingChatModel
from tests.conftest import TestSession
from tests.test_workflow_runs import _job, _published, _start

__all__ = ["fresh_limits"]


class PaidReply:
    """A provider reply with deterministic usage for the independent chat run."""

    async def astream(
        self, *_args: Any, **_kwargs: Any
    ) -> AsyncIterator[tuple[AIMessage, dict[str, Any]]]:
        yield (
            AIMessage(
                content="paid response",
                usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            ),
            {},
        )

    async def aget_state(self, _config: Any) -> SimpleNamespace:
        return SimpleNamespace(tasks=())


async def _assert_single_chat_charge() -> None:
    async with TestSession() as observer:
        posted, requests = (
            await observer.execute(
                select(
                    func.sum(DailySpendUser.total_cost_usd),
                    func.sum(DailySpendUser.request_count),
                ).filter_by(user_id=TEST_USER_ID, org_id=TEST_ORG_ID)
            )
        ).one()
        assert posted == Decimal(10)
        assert requests == 2
        receipt = (await observer.scalars(select(SpendEvent))).one()
        assert receipt.settled_at is not None
        assert (receipt.user_id, receipt.org_id) == (TEST_USER_ID, TEST_ORG_ID)
        assert (receipt.cost_usd, receipt.request_count) == (Decimal(2), 1)


@pytest.mark.asyncio
@pytest.mark.usefixtures("concurrent_sqlite_sessions", "fresh_limits")
@pytest.mark.parametrize("charge", [True, False], ids=["settled-while-running", "invalid-output"])
async def test_agent_step_records_the_guard_outcome(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, charge: bool
) -> None:
    workflow_id, agent = await _published(client, db)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    member.weekly_spend_limit = Decimal(10)
    await spend(db, "8")
    await admit_run(db, attribution(agent.id), enforce=True)
    await db.rollback()
    queue = DailySpendUpdateQueue()
    queue._session_factory = TestSession
    monkeypatch.setattr(usage_guard, "async_session", TestSession)
    hooks = HookRegistry()
    hooks.register(SpendHook())
    monkeypatch.setattr(agent_stream_runner, "hooks", hooks)
    monkeypatch.setattr(spend_hook, "spend_queue", queue)

    step_model = FakeToolBindingChatModel(
        responses=[
            AIMessage(content="", tool_calls=[{"id": "step", "name": "finish_step", "args": {}}]),
            AIMessage(content="answer outside the declared schema"),
        ]
    )
    completed_tools = []
    at_tool: asyncio.Future[AgentConfig] = asyncio.get_running_loop().create_future()
    release_tool = asyncio.Event()

    async def prepare(cfg: AgentConfig, **kwargs: Any) -> tuple[Any, list[Any], dict[str, Any]]:
        if cfg.thread_id == "other-chat":
            return PaidReply(), [HumanMessage("independent chat")], {}
        guards = await usage_guard.with_usage_guard([], cfg)
        assert len(guards) == 1

        @tool
        async def finish_step() -> str:
            """Finish the current unit of work before returning to the agent."""
            if charge:
                at_tool.set_result(cfg)
                await release_tool.wait()
            completed_tools.append("done")
            return "done"

        graph = create_agent(step_model, tools=[finish_step], middleware=guards)
        return graph, [HumanMessage("start")], {}

    monkeypatch.setattr(agent_stream_runner, "_prepare_agent", prepare)
    run = await _start(client, workflow_id)
    step = asyncio.create_task(_job(run["id"]))
    try:
        if charge:
            cfg = await asyncio.wait_for(at_tool, timeout=10)
            payer = replace(
                cfg,
                thread_id="other-chat",
                output_schema=None,
                cost_per_input_token=1,
                cost_per_output_token=1,
            )
            frames = [frame async for frame in agent_stream_runner.execute_agent_stream(payer, [])]
            assert any("paid response" in frame for frame in frames)
            await queue.stop()
            await _assert_single_chat_charge()
            await queue.recover()
            await _assert_single_chat_charge()
    finally:
        release_tool.set()
        outcome = await asyncio.wait_for(step, timeout=10)
    assert outcome == {"outcome": "failed"}
    detail = (await client.get(f"/api/workflow-runs/{run['id']}")).json()
    expected = "quota_exceeded" if charge else "output_schema_invalid"
    assert (detail["status"], detail["error_code"]) == ("failed", expected)
    first, failed = detail["steps"]
    assert (first["node_id"], first["status"]) == ("start", "completed")
    assert (failed["node_id"], failed["status"], failed["error_code"]) == (
        "classify",
        "failed",
        expected,
    )
    assert completed_tools == ["done"]
    assert step_model.calls == (1 if charge else 2)
    warnings = await db.scalars(
        select(Notification).filter_by(
            kind="usage.limit_warning", user_id=TEST_USER_ID, org_id=TEST_ORG_ID
        )
    )
    assert sorted(item.payload["threshold"] for item in warnings) == ([80, 100] if charge else [80])
