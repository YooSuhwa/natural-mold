"""A07: the next model call sees another stream's settled spend after the cache expires."""

import asyncio
import time
from decimal import Decimal
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent_runtime import agent_stream_runner
from app.agent_runtime.runtime import usage_guard
from app.agent_runtime.runtime_config import AgentConfig
from app.hooks import HookRegistry, SpendHook
from app.hooks.builtin import spend_hook
from app.models.daily_spend_user import DailySpendUser
from app.models.organization import OrganizationMember
from app.services.spend_writer import DailySpendUpdateQueue
from app.tenancy import limit_alerts, limits
from tests.authz.h03_support import ME, TEST_ORG_ID
from tests.authz.h06_support import spend
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_h06_in_run_stop import FakeToolBindingChatModel
from tests.authz.unit_scope_fixture import ensure_unit_scope


@pytest.mark.parametrize("prior", [0, 8], ids=["cached", "at-80-percent"])
async def test_weekly_limit_between_two_live_runs(
    prior: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    committing, allow_commit, committed = (asyncio.Event() for _ in range(3))
    entered = [asyncio.Event() for _ in range(2)]
    release = [asyncio.Event() for _ in range(2)]

    class DelayedCommit(AsyncSession):
        async def commit(self) -> None:
            committing.set()
            await allow_commit.wait()
            await super().commit()
            committed.set()

    @tool
    async def hold(step: int) -> str:
        """Keep the run active until the scheduled observation."""
        entered[step].set()
        await release[step].wait()
        return f"finished step {step}"

    with rls_lab() as lab:
        engine = create_async_engine(async_url(lab.admin_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        writer = DailySpendUpdateQueue()
        writer._session_factory = async_sessionmaker(engine, class_=DelayedCommit)
        registry = HookRegistry()
        registry.register(SpendHook())
        monkeypatch.setattr(agent_stream_runner, "hooks", registry)
        monkeypatch.setattr(spend_hook, "spend_queue", writer)
        monkeypatch.setattr(usage_guard, "async_session", sessions)
        monkeypatch.setattr(limit_alerts, "async_session", sessions)
        limits.reset_cache()

        async def ledger() -> tuple[Decimal, int]:
            async with sessions() as db:
                row = await db.scalar(select(DailySpendUser).filter_by(user_id=ME.id))
                return (row.total_cost_usd, row.request_count) if row else (Decimal(0), 0)

        async with sessions() as db:
            context = await ensure_unit_scope(db, ME)
            member = await db.get(OrganizationMember, (TEST_ORG_ID, ME.id))
            assert member is not None
            member.weekly_spend_limit = Decimal(10)
            await db.commit()
            if prior:
                await spend(db, str(prior), user_id=ME.id)

        cfg = AgentConfig(
            "test",
            "paid-script",
            None,
            None,
            "",
            [],
            "settlement",
            org_context=context,
            user_id=str(ME.id),
            cost_per_input_token=1,
            cost_per_output_token=1,
        )
        paying_model = FakeToolBindingChatModel(
            responses=[
                AIMessage(
                    content="paid response",
                    usage_metadata={
                        "input_tokens": 9 - prior,
                        "output_tokens": 1,
                        "total_tokens": 10 - prior,
                    },
                )
            ]
        )

        async def prepare(*args: Any, **kwargs: Any) -> tuple[Any, list[Any], dict[str, Any]]:
            middleware = await usage_guard.with_usage_guard([], cfg)
            return create_agent(paying_model, middleware=middleware), [HumanMessage("pay")], {}

        monkeypatch.setattr(agent_stream_runner, "_prepare_agent", prepare)
        waiting_model = FakeToolBindingChatModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[{"name": "hold", "args": {"step": i}, "id": f"hold-{i}"}],
                )
                for i in range(2)
            ]
        )
        cache_start = time.monotonic()
        guards = await usage_guard.with_usage_guard([], cfg)
        assert len(guards) == 1
        graph = create_agent(waiting_model, tools=[hold], middleware=guards)
        waiting = asyncio.create_task(graph.ainvoke({"messages": [HumanMessage("wait")]}))
        try:
            await writer.start()
            await asyncio.wait_for(entered[0].wait(), 5)
            events = [s async for s in agent_stream_runner.execute_agent_stream(cfg, [])]
            assert paying_model.calls == 1 and any("message_end" in s for s in events)
            await asyncio.wait_for(committing.wait(), 5)
            await asyncio.sleep(5.1)
            assert await ledger() == (prior, int(bool(prior)))
            assert waiting_model.calls == 1
            allow_commit.set()
            await asyncio.wait_for(committed.wait(), 5)
            assert await ledger() == (10, int(bool(prior)) + 1)
            release[0].set()
            if not prior:
                await asyncio.wait_for(entered[1].wait(), 2)
                assert waiting_model.calls == 2
                assert time.monotonic() - cache_start < limits.CACHE_SECONDS
                # Count from after the first lookup to guarantee the cached read has expired.
                await asyncio.sleep(limits.CACHE_SECONDS - (time.monotonic() - cache_start) + 0.5)
                release[1].set()
            messages = (await asyncio.wait_for(waiting, 5))["messages"]
            assert waiting_model.calls == (1 if prior else 2)
            assert isinstance(messages[-2], ToolMessage)
            assert messages[-2].content == f"finished step {0 if prior else 1}"
            assert messages[-1].additional_kwargs["moldy_stop"]["blocking_reasons"] == ["week"]
            assert await ledger() == (10, int(bool(prior)) + 1)
        finally:
            allow_commit.set()
            for event in release:
                event.set()
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
            await writer.stop()
            limits.reset_cache()
            await engine.dispose()
