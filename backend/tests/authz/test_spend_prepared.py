"""Prepared model usage is charged once, including recovered, unbooked measurements."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.lease_bound_model import LeaseSendGuard
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.runtime_hydration_guard import active_lease_run
from app.hooks.builtin import spend_hook
from app.llm_gateway.adapters import send_once
from app.llm_gateway.contracts import CallSpec, NullLedger, Route, Usage
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.ledger import PostgresLedger
from app.llm_gateway.receipts import current_event
from app.models.daily_spend_model import DailySpendModel
from app.models.daily_spend_user import DailySpendUser
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.services import spend_events, spend_journal, spend_writer
from app.services.spend_writer import DailySpendUpdateQueue, SpendEntry
from app.services.usage_aggregate import get_daily_spend
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_agent_api_testkit as api
from tests.authz import prepared_materialization_testkit as kit
from tests.authz import prepared_trigger_testkit as trigger
from tests.authz.test_prepared_agent_api_entry import _run
from tests.conftest import TestSession


def paid(reply: AIMessage) -> AIMessage:
    reply.usage_metadata = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
    return reply


async def price(db: AsyncSession, name: str, value: str) -> Model:
    model = (await db.scalars(select(Model).filter_by(model_name=name))).one()
    model.cost_per_input_token = model.cost_per_output_token = Decimal(value)
    await db.commit()
    return model


@pytest.mark.parametrize(
    ("mode", "booked"),
    [
        pytest.param("wait", True, id="wait"),
        pytest.param("stream", True, id="stream"),
        pytest.param("trigger", True, id="trigger"),
        pytest.param("wait", False, id="unbooked_wait"),
        pytest.param("stream", False, id="unbooked_stream"),
        pytest.param("trigger", False, id="unbooked_trigger"),
        pytest.param("trigger_disconnect", False, id="trigger_disconnect"),
        pytest.param("trigger_lost_ack", False, id="trigger_lost_ack"),
    ],
)
async def test_prepared_priced_dispatch(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, booked: bool
) -> None:
    if not booked:
        create = kit.ScriptedFactory.__call__

        def unbooked_model(
            factory: kit.ScriptedFactory, spec: LeaseModelSpec, guard: LeaseSendGuard
        ) -> kit.FakeOwned:
            """Keep the lease and send path, but simulate a measurement with no ledger receipt."""
            assert isinstance(guard, GatewayGuard)
            assert isinstance(guard.ledger, PostgresLedger)
            return create(factory, spec, replace(guard, ledger=NullLedger()))

        monkeypatch.setattr(kit.ScriptedFactory, "__call__", unbooked_model)
    writer = DailySpendUpdateQueue()
    writer._session_factory = TestSession
    writer.journal_dir = tmp_path / "journal"
    inside: list[SpendEntry] = []
    persist = spend_journal.save

    def observe(root: Path, entry: SpendEntry) -> spend_journal.Ticket:
        if active_lease_run():
            inside.append(entry)
        return persist(root, entry)

    monkeypatch.setattr(spend_journal, "save", observe)
    monkeypatch.setattr(spend_hook, "spend_queue", writer)
    attempts: list[UUID] = []
    if mode in ("trigger_disconnect", "trigger_lost_ack"):
        original = spend_writer.stage

        async def interrupt(entry: SpendEntry, maker: spend_events.Maker) -> None:
            attempts.append(entry.event_id)
            if len(attempts) == 1:
                if mode == "trigger_lost_ack":
                    await original(entry, maker)
                raise ConnectionError("lost database connection")
            await original(entry, maker)

        monkeypatch.setattr(spend_writer, "stage", interrupt)
    if mode.startswith("trigger"):
        scheduled = await trigger.seed_trigger(db)
        root = await price(db, scheduled.root_model, "0.05")
        trigger.install(
            monkeypatch, tmp_path, scheduled, {scheduled.root_model: [paid(AIMessage("done"))]}
        )
        run = await trigger.execute(scheduled)
        assert run is not None and run.status == "success"
        if mode != "trigger":
            assert len(attempts) == 2 and attempts[0] == attempts[1]
            assert [root.model_name] == kit.SENDS
        user = scheduled.graph.context.user_id
        expected = {root.id: (1, Decimal("0.25"))}
    else:

        def scripts(seed: adapter.Seeded) -> dict[str, list[AIMessage]]:
            return {
                seed.root_model: [
                    paid(kit.task_call(seed.child_name, "delegate")),
                    paid(AIMessage("done")),
                ],
                seed.child_model: [paid(AIMessage("helped"))],
            }

        api.enable(monkeypatch)
        call = await api.seed_api_run(db, tmp_path, monkeypatch, scripts, mode=mode)
        api.forbid_legacy(monkeypatch)
        root = await price(db, call.seeded.root_model, "0.05")
        child = await price(db, call.seeded.child_model, "0.10")
        assert "done" in await _run(call, mode)
        assert [root.model_name, child.model_name, root.model_name] == kit.SENDS
        user = call.key.user_id
        expected = {root.id: (2, Decimal("0.50")), child.id: (1, Decimal("0.50"))}
    await writer.stop()
    if booked:
        assert not inside
    else:
        assert len(inside) == len(kit.SENDS)
        assert all(entry.user_id == user for entry in inside)
        assert {e.model_id for e in inside} == set(expected)
    async with TestSession() as check:
        events = list(await check.scalars(select(SpendEvent).where(SpendEvent.user_id == user)))
        assert len(events) == sum(count for count, _amount in expected.values())
        assert all(row.settled_at is not None for row in events)
        if booked:
            assert all(row.purpose and row.cost_source == "catalog" for row in events)
        else:
            assert {row.event_id for row in events} == {entry.event_id for entry in inside}
        actual = {
            r.model_id: (r.request_count, r.total_cost_usd)
            for r in await check.scalars(select(DailySpendModel))
        }
        assert actual == expected
        [member] = list(await check.scalars(select(DailySpendUser)))
        assert member.user_id == user
        assert member.total_cost_usd == sum(cost for _, cost in expected.values())
        rows = await get_daily_spend(
            check,
            user_id=user,
            target_kind="model",
            group_by="target",
            from_date=member.date,
            to_date=member.date,
        )
        assert {
            r["target_id"]: (r["request_count"], Decimal(str(r["total_cost_usd"]))) for r in rows
        } == {str(k): v for k, v in expected.items()}


async def test_prepared_send_without_input_keeps_the_model_receipt_separate_from_auxiliary_cost(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduled = await trigger.seed_trigger(db)
    root = await price(db, scheduled.root_model, "0.05")
    context = scheduled.graph.context
    writer = DailySpendUpdateQueue()
    writer._session_factory = TestSession
    writer.journal_dir = tmp_path / "journal"
    monkeypatch.setattr(spend_hook, "spend_queue", writer)
    trigger.install(monkeypatch, tmp_path, scheduled, {root.model_name: [paid(AIMessage("done"))]})
    auxiliary = GatewayGuard.of(
        CallSpec("moderation", context.tenant_id, context.org_id, context.user_id),
        Route("fixture", "content-check", ""),
        PostgresLedger(TestSession),
    )
    model_events: list[UUID] = []

    async def check_content() -> str:
        return "ok"

    async def generate(
        self: kit.GuardedScriptedModel,
        messages: Any,
        stop: Any = None,
        run_manager: Any = None,
        **kw: Any,
    ) -> ChatResult:
        active = current_event(None)
        assert active is not None
        model_events.append(active)
        await send_once(
            auxiliary,
            check_content,
            input_tokens=0,
            measure=lambda _: Usage(provider_cost=Decimal("0.03")),
        )

        async def attempt() -> ChatResult:
            return self._generate(messages, stop=stop, **kw)

        return await self._guard.send(attempt)

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", generate)
    result = await trigger.execute(scheduled)
    await writer.stop()
    assert result is not None and result.status == "success"
    [event] = model_events
    async with TestSession() as check:
        rows = list(await check.scalars(select(SpendEvent).filter_by(user_id=context.user_id)))
        assert len(rows) == 2
        [model] = [row for row in rows if row.event_id == event]
        [extra] = [row for row in rows if row.purpose == "moderation"]
        assert model.model_id == root.id and model.cost_usd == Decimal("0.25")
        assert extra.event_id != event and extra.model_id is None
        assert extra.cost_usd == Decimal("0.03")
        member = (
            await check.scalars(select(DailySpendUser).filter_by(user_id=context.user_id))
        ).one()
        assert member.total_cost_usd == Decimal("0.28")
