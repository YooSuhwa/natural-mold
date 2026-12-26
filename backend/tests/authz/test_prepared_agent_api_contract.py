"""I17: flag-off / unsupported-shape fallback and the unchanged HTTP response contract."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import runtime_service
from app.config import settings
from app.models.agent import Agent
from app.services import agent_execution_runtime
from tests.authz import prepared_agent_api_testkit as apikit
from tests.authz import prepared_materialization_testkit as kit


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("gateway", [True, False])
@pytest.mark.parametrize("shape", ["middleware", "model_params", "provider"])
async def test_api_uses_a_lease_for_supported_models_and_falls_back_only_when_needed(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    gateway: bool,
    shape: str,
) -> None:
    if not gateway:
        monkeypatch.setattr(settings, "llm_gateway_callers", "")
    apikit.enable(monkeypatch, enabled)
    api = await apikit.seed_api_run(db, tmp_path, monkeypatch)
    agent = await db.get(Agent, api.seeded.graph.agent_id)
    assert agent is not None
    if shape == "provider":
        from app.models.model import Model

        model = await db.get(Model, agent.model_id)
        assert model is not None
        model.provider = "bedrock"
    elif shape == "model_params":
        agent.model_params = {"reasoning_effort": "high"}
    else:
        agent.middleware_configs = [{"type": "model_retry", "params": {}}]
    await db.commit()
    calls: list[Any] = []
    materialized: list[Any] = []
    original = agent_execution_runtime.materialize_prepared_execution

    async def legacy(cfg: Any, messages: Any, **kwargs: Any) -> str:
        calls.append((cfg, kwargs["moldy_source"]))
        return "legacy"

    async def materialize_spy(*args: Any, **kwargs: Any) -> Any:
        materialized.append(1)
        return await original(*args, **kwargs)

    monkeypatch.setattr(runtime_service, "execute_agent_invoke", legacy)
    monkeypatch.setattr(agent_execution_runtime, "materialize_prepared_execution", materialize_spy)

    leased = enabled and gateway and shape != "provider"
    expected = "done" if leased else "legacy"
    assert await runtime_service.execute_owned_wait(api.execution) == expected

    assert calls == ([] if leased else [(api.execution.config, "api")])
    assert materialized == ([1] if enabled else [])
    assert ([api.seeded.root_model] if leased else []) == kit.SENDS
    state = await apikit.rows(api)
    assert state.run.status == "completed"
    assert (state.run.runtime_materialized_at is not None) is leased
    [envelope] = state.envelopes
    assert envelope.output == {"answer": expected}
    assert envelope.finished_at == state.run.completed_at


async def _post_wait(client: AsyncClient, api: apikit.ApiRun, agent_id: str) -> dict[str, Any]:
    response = await client.post(
        "/v1/runs/wait",
        headers={"Authorization": f"Bearer {api.cleartext}"},
        json={"agent_id": agent_id, "input": {"messages": apikit.MESSAGES}},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("worker", [False, True])
async def test_http_wait_response_contract_is_unchanged(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_client: AsyncClient,
    worker: bool,
) -> None:
    from app.conversation_runs import site
    from app.jobs import registry

    monkeypatch.setattr(registry, "_TYPES", dict(registry._TYPES))
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    site.forget_workers()
    api = await apikit.seed_api_run(db, tmp_path, monkeypatch, with_child=False)
    agent = await db.get(Agent, api.execution.root_agent_id)
    assert agent is not None
    agent.runtime_policy = {"version": 1}
    await db.commit()
    agent_id = agent.runtime_name or f"agent_{agent.id.hex[:12]}"

    async def legacy(*_a: Any, **_k: Any) -> str:
        return "done"

    monkeypatch.setattr(runtime_service, "execute_agent_invoke", legacy)
    apikit.enable(monkeypatch, False)
    legacy_body = await _post_wait(raw_client, api, agent_id)
    apikit.enable(monkeypatch)
    apikit.forbid_legacy(monkeypatch)
    if worker:
        from tests.test_agent_api_run_jobs import _call, _worker

        monkeypatch.setattr(settings, "chat_run_execution", "worker")
        try:
            response = await _call(
                raw_client, api.cleartext, agent_id, await _worker(), monkeypatch
            )
        finally:
            site.forget_workers()
        assert response.status_code == 200, response.text
        prepared_body = response.json()
    else:
        prepared_body = await _post_wait(raw_client, api, agent_id)

    assert [api.seeded.root_model] == kit.SENDS
    assert set(prepared_body) == set(legacy_body)
    for body in (legacy_body, prepared_body):
        assert body["status"] == "succeeded" and body["output"] == {"answer": "done"}
    assert prepared_body["id"] != legacy_body["id"]
