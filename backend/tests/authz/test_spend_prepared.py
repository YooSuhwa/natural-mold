"""Prepared leases must account for model sends after the lease closes."""

from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_hydration_guard import active_lease_run
from app.hooks.builtin import spend_hook
from app.models.daily_spend_model import DailySpendModel
from app.models.daily_spend_user import DailySpendUser
from app.models.model import Model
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
    "mode", ["wait", "stream", "trigger", "trigger_disconnect", "trigger_lost_ack"]
)
async def test_prepared_priced_dispatch(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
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
    assert len(inside) == len(kit.SENDS)
    assert all(entry.user_id == user for entry in inside)
    assert {e.model_id for e in inside} == set(expected)
    async with TestSession() as check:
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
