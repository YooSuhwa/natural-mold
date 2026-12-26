from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import runtime_service
from app.models.model import Model
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_agent_api_testkit as api
from tests.authz import prepared_materialization_testkit as models
from tests.authz import prepared_trigger_testkit as schedule


async def retire_today(db: AsyncSession, original_name: str) -> None:
    original = await db.scalar(select(Model).where(Model.model_name == original_name))
    assert original is not None
    successor = Model(provider="anthropic", model_name="replacement", display_name="Replacement")
    db.add(successor)
    await db.flush()
    original.retires_on = datetime.now(UTC).date()
    original.successor_model_id = successor.id
    await db.commit()


async def test_agent_api_execution_keeps_the_deployed_model_on_retirement_day(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = adapter.seed

    async def before_deployment(db: AsyncSession, **options: Any) -> adapter.Seeded:
        agent = await seed(db, **options)
        await retire_today(db, agent.root_model)
        return agent

    monkeypatch.setattr(adapter, "seed", before_deployment)
    api.enable(monkeypatch)
    accepted = await api.seed_api_run(db, tmp_path, monkeypatch, with_child=False)
    api.forbid_legacy(monkeypatch)
    assert accepted.execution.config.model_name == accepted.seeded.root_model
    assert await runtime_service.execute_owned_wait(accepted.execution) == "done"
    run = (await api.rows(accepted)).run
    assert run.status == "completed" and run.routed_model_id is None
    assert set(models.SENDS) == {accepted.seeded.root_model}


async def test_scheduled_execution_keeps_the_original_model_on_retirement_day(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await schedule.seed_trigger(db)
    await retire_today(db, agent.root_model)
    schedule.install(monkeypatch, tmp_path, agent, {agent.root_model: [AIMessage("예약 완료")]})
    event = await schedule.execute(agent)
    assert event is not None
    [saved] = await schedule.trigger_runs(agent)
    assert saved.id == event.id and (saved.status, saved.output_preview) == ("success", "예약 완료")
    run = await schedule.conversation_run(saved.conversation_run_id)
    assert run.status == "completed" and run.routed_model_id is None
    assert set(models.SENDS) == {agent.root_model}
