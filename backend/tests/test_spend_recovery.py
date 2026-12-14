"""Accounting boundaries for calls that do not own a terminal database transaction."""

import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import agent_stream_runner
from app.agent_runtime.runtime_config import AgentConfig
from app.database import session_tenant
from app.hooks import HookRegistry, SpendHook
from app.hooks.builtin import spend_hook
from app.models.daily_spend_user import DailySpendUser
from app.services import spend_flush
from app.services.spend_writer import DailySpendUpdateQueue, SpendEntry
from tests.authz.test_h06_in_run_stop import FakeToolBindingChatModel
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession


def writer() -> DailySpendUpdateQueue:
    q = DailySpendUpdateQueue(max_queue_size=1)
    q._session_factory = TestSession
    return q


def charge() -> SpendEntry:
    return SpendEntry(
        datetime.now(UTC).date(),
        uuid.uuid4(),
        3,
        2,
        Decimal("0.25"),
        tenant_id=uuid.uuid4(),
        org_id=uuid.uuid4(),
    )


async def totals() -> dict[uuid.UUID, tuple[int, int, int, Decimal]]:
    async with TestSession() as db:
        return {
            r.user_id: (r.request_count, r.total_tokens_in, r.total_tokens_out, r.total_cost_usd)
            for r in await db.scalars(select(DailySpendUser))
        }


async def test_full_queue_recovers() -> None:
    q = writer()
    a, b = charge(), charge()
    await q.add(a)
    await q.add(b)
    await q.stop()
    assert await totals() == {e.user_id: (1, 3, 2, Decimal("0.25")) for e in (a, b)}


async def test_no_loop_producer() -> None:
    q, e = writer(), charge()
    await asyncio.to_thread(asyncio.run, q.add(e))
    await q.stop()
    assert await totals() == {e.user_id: (1, 3, 2, Decimal("0.25"))}


async def test_partial_commit_and_redelivery(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = charge(), charge()
    original = spend_flush.upsert_axis

    async def fail_b(db: AsyncSession, *args: Any) -> None:
        if session_tenant(db) == b.tenant_id:
            raise RuntimeError("rollback B")
        await original(db, *args)

    q = writer()
    q._max_queue_size = 2
    await q.add(a)
    await q.add(b)
    with monkeypatch.context() as patch:
        patch.setattr(spend_flush, "upsert_axis", fail_b)
        await q.stop()
    assert await totals() == {a.user_id: (1, 3, 2, Decimal("0.25"))}
    await writer()._flush_batch([a, b])
    assert await totals() == {e.user_id: (1, 3, 2, Decimal("0.25")) for e in (a, b)}


@pytest.mark.parametrize("mode", ["invoke", "stream"])
@pytest.mark.parametrize("fail_after_first", [False, True])
async def test_two_calls_same_run(
    mode: str, monkeypatch: pytest.MonkeyPatch, fail_after_first: bool
) -> None:
    q = writer()
    registry = HookRegistry()
    registry.register(SpendHook())
    monkeypatch.setattr(spend_hook, "spend_queue", q)
    monkeypatch.setattr(agent_stream_runner, "hooks", registry)
    user = uuid.uuid4()
    cfg = AgentConfig(
        "test",
        "two-calls",
        None,
        None,
        "",
        [],
        "billing",
        org_context=unit_context(user),
        user_id=str(user),
        cost_per_input_token=0.05,
        cost_per_output_token=0.05,
    )

    before_tool = []

    @tool
    async def again() -> str:
        """Continue."""
        # A second worker can recover the completed model even if this task dies here.
        await writer().recover()
        before_tool.append(await totals())
        if fail_after_first:
            raise RuntimeError("tool down")
        return "ok"

    model = FakeToolBindingChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": "again", "args": {}, "id": "first"}],
                usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
            ),
            AIMessage(
                content="done",
                usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
            ),
        ]
    )

    async def prepare(*args: Any, **kwargs: Any) -> tuple[Any, list[Any], dict[str, Any]]:
        return create_agent(model, tools=[again]), [HumanMessage("run")], {}

    monkeypatch.setattr(agent_stream_runner, "_prepare_agent", prepare)
    if fail_after_first:
        if mode == "invoke":
            with pytest.raises(RuntimeError, match="tool down"):
                await agent_stream_runner.execute_agent_invoke(cfg, [])
        else:
            errors = []
            assert [
                s
                async for s in agent_stream_runner.execute_agent_stream(cfg, [], error_sink=errors)
            ]
            assert errors
        assert model.calls == 1
        await q.stop()
        assert await totals() == {user: (1, 3, 2, Decimal("0.25"))}
        return
    if mode == "invoke":
        assert await agent_stream_runner.execute_agent_invoke(cfg, []) == "done"
    else:
        assert [s async for s in agent_stream_runner.execute_agent_stream(cfg, [])]
    assert before_tool == [{user: (1, 3, 2, Decimal("0.25"))}]
    assert model.calls == 2
    await q.stop()
    assert await totals() == {user: (2, 6, 4, Decimal("0.50"))}


@pytest.mark.parametrize("hook_first", [False, True])
async def test_terminal_receipts_recover_missing_hook_without_rebilling(hook_first: bool) -> None:
    from app.agent_runtime.run_metrics import RunMetricsAccumulator
    from app.authz.conversation_scope import require_conversation_agent_id
    from app.hooks.base import ModelCharge
    from app.models.conversation import Conversation
    from app.models.spend_event import SpendEvent
    from app.services import conversation_run_service
    from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
    from tests.conftest import TEST_USER_ID
    from tests.integration._seed import seed_conversation_with_agent

    conversation_id = await seed_conversation_with_agent(model_name="priced")
    q = writer()
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conversation),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="test",
        )
        await db.commit()
        metrics = RunMetricsAccumulator(started_at=None)
        calls = [ModelCharge(uuid.uuid4(), 3, 2, 0.25) for _ in range(2)]
        for call in calls:
            metrics.record_charge(call)
            metrics.record_charge(call)
        metrics.record_private_model_usage(
            "two", {"usage_metadata": {"input_tokens": 6, "output_tokens": 4}}
        )
        snapshot = metrics.finalize("completed")
        assert "model_charges" not in snapshot.to_persistence_payload()
        if hook_first:
            await q.add(
                SpendEntry(
                    datetime.now(UTC).date(),
                    TEST_USER_ID,
                    3,
                    2,
                    Decimal("0.25"),
                    agent_id=run.agent_id,
                    tenant_id=unit_context(TEST_USER_ID).tenant_id,
                    org_id=run.org_id,
                    event_id=calls[0].event_id,
                )
            )
            await q.stop()
        for _ in range(2):
            await persist_run_metrics_and_usage(db, run=run, snapshot=snapshot, model_name="priced")
            await db.commit()
            await writer().recover()
        assert await totals() == {TEST_USER_ID: (2, 6, 4, Decimal("0.5"))}
        assert len(list(await db.scalars(select(SpendEvent)))) == 2
        from app.services.usage_aggregate import get_daily_spend
        from app.services.usage_service import get_agent_usage

        day = datetime.now(UTC).date()
        rows = await get_daily_spend(
            db,
            user_id=TEST_USER_ID,
            target_kind="agent",
            context=unit_context(TEST_USER_ID),
            from_date=day,
            to_date=day,
        )
        assert [(r["request_count"], r["total_cost_usd"]) for r in rows] == [(2, 0.5)]
        assert run.agent_id is not None
        for caller in (None, TEST_USER_ID, uuid.uuid4()):
            result = await get_agent_usage(db, run.agent_id, caller_user_id=caller)
            expected = (10, 0.5) if caller in (None, TEST_USER_ID) else (0, 0)
            assert (result["total_tokens"], result["estimated_cost_usd"]) == expected


async def test_recovery_bypasses_a_broken_first_posting(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    q = writer()
    q._batch_size = 1
    a = charge()
    b = replace(a, event_id=uuid.UUID(int=(1 << 128) - 1), user_id=uuid.uuid4())
    await q.add(a)
    await q.add(b)
    original = spend_flush.upsert_axis

    async def fail_a(db: AsyncSession, table: Any, column: str, buckets: Any) -> None:
        if any(key[-1] == a.user_id for key in buckets):
            raise RuntimeError("first item unavailable")
        await original(db, table, column, buckets)

    with monkeypatch.context() as patch:
        patch.setattr(spend_flush, "upsert_axis", fail_a)
        for _ in range(2):
            await q.recover()
        assert await totals() == {b.user_id: (1, 3, 2, Decimal("0.25"))}
    await q.stop()
    assert await totals() == {e.user_id: (1, 3, 2, Decimal("0.25")) for e in (a, b)}


async def test_provider_token_usage_survives_first_stage_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import spend_writer

    q = writer()
    registry = HookRegistry()
    registry.register(SpendHook())
    monkeypatch.setattr(spend_hook, "spend_queue", q)
    monkeypatch.setattr(agent_stream_runner, "hooks", registry)
    attempts = []
    stage = spend_writer.stage

    async def fail_first(entry: SpendEntry, maker: Any) -> None:
        attempts.append(entry.event_id)
        if len(attempts) == 1:
            raise ConnectionError("unavailable before commit")
        await stage(entry, maker)

    monkeypatch.setattr(spend_writer, "stage", fail_first)
    user = uuid.uuid4()
    cfg = AgentConfig(
        "test",
        "reported",
        None,
        None,
        "",
        [],
        "billing",
        org_context=unit_context(user),
        user_id=str(user),
        cost_per_input_token=0.05,
        cost_per_output_token=0.05,
    )
    model = FakeToolBindingChatModel(
        responses=[
            AIMessage(
                "done",
                response_metadata={
                    "token_usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
                },
            )
        ]
    )

    async def prepare(*args: Any, **kwargs: Any) -> tuple[Any, list[Any], dict[str, Any]]:
        return create_agent(model), [HumanMessage("run")], {}

    monkeypatch.setattr(agent_stream_runner, "_prepare_agent", prepare)
    assert await agent_stream_runner.execute_agent_invoke(cfg, []) == "done"
    await q.stop()
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert model.calls == 1
    assert await totals() == {user: (1, 3, 2, Decimal("0.25"))}


def test_empty_child_pricing_preserves_existing_chat_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import fields

    from app.chat_recovery import identity
    from tests.agent_runtime.test_chat_recovery_identity import _config

    cfg = _config()
    with monkeypatch.context() as legacy:
        legacy.setattr(
            identity,
            "fields",
            lambda config: [f for f in fields(config) if f.name != "child_spend_models"],
        )
        old_pin = identity.recovery_runtime_digest(cfg)
    assert old_pin is not None
    assert identity.recovery_runtime_digest(cfg) == old_pin


def test_child_pricing_is_stable_and_bound_to_the_chat_pin() -> None:
    from dataclasses import replace

    from app.agent_runtime.runtime_config import SpendModel
    from app.chat_recovery.identity import recovery_runtime_digest
    from tests.agent_runtime.test_chat_recovery_identity import _config

    cfg = _config()
    first = SpendModel(uuid.uuid4(), 0.05, 0.10)
    second = SpendModel(uuid.uuid4(), None, 0.10)
    cfg.child_spend_models.update(research=first, review=second)
    original = recovery_runtime_digest(cfg)
    assert original is not None
    rebound = replace(cfg, child_spend_models={"review": second, "research": first})
    assert recovery_runtime_digest(rebound) == original
    for changed in (
        replace(first, model_id=uuid.uuid4()),
        replace(first, input_rate=None),
        replace(first, output_rate=0.20),
    ):
        rebound.child_spend_models["research"] = changed
        assert recovery_runtime_digest(rebound) not in (None, original)
