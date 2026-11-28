"""A blocking Agent API run handed to a run worker: same answers, executed once."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import API_JOB
from app.exceptions import ValidationError
from app.jobs import registry, service
from app.jobs.worker import Worker
from app.models.agent_api import AgentApiKey, AgentApiRun
from app.models.audit_event import AuditEvent
from app.models.job import Job
from tests.conftest import TestSession
from tests.job_wait_helpers import waiting_for_job
from tests.test_agent_runtime_public_api import (
    _seed_deployed_agent_with_key as seed_deployed_agent_with_key,
)

pytestmark = pytest.mark.anyio
INVOKE = "app.agent_api.runtime_service.execute_agent_invoke"
BODY = {"input": {"messages": [{"role": "user", "content": "Hi"}]}, "user": "external-user-1"}


@pytest.fixture(autouse=True)
def _worker_mode(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)  # noqa: SLF001
    site.forget_workers()
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    yield
    site.forget_workers()
    registry._TYPES.clear()  # noqa: SLF001
    registry._TYPES.update(saved)  # noqa: SLF001


async def _worker(name: str = "runs-1") -> Worker:
    worker = Worker(worker_id=name, concurrency=2, maker=TestSession, types=(API_JOB,))
    await worker._beat_worker()  # noqa: SLF001 - what the worker loop does every poll
    site.forget_workers()
    return worker


async def _jobs() -> list[Job]:
    async with TestSession() as db:
        return list(await db.scalars(select(Job).where(Job.type == API_JOB)))


async def _run() -> AgentApiRun:
    async with TestSession() as db:
        return (await db.scalars(select(AgentApiRun))).one()


def _invoke(monkeypatch: pytest.MonkeyPatch, answer: Any = "Hello from the worker") -> list[Any]:
    seen: list[Any] = []

    async def fake_invoke(cfg: Any, messages: Any, **_: Any) -> str:
        seen.append((cfg, messages))
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    monkeypatch.setattr(INVOKE, fake_invoke)
    return seen


async def _call(
    client: AsyncClient,
    cleartext: str,
    agent_id: str,
    worker: Worker | None,
    monkeypatch: pytest.MonkeyPatch,
) -> Response:
    waiting = waiting_for_job(monkeypatch)
    request = asyncio.create_task(
        client.post(
            "/v1/runs/wait",
            headers={"Authorization": f"Bearer {cleartext}"},
            json={"agent_id": agent_id, **BODY},
        )
    )
    if worker is not None:
        await asyncio.wait_for(waiting.wait(), 10)
        assert await worker.run_once() == 1
        await worker.drain()
    return await asyncio.wait_for(request, 10)


async def test_the_api_accepts_and_a_worker_executes(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _invoke(monkeypatch)
    worker = await _worker()

    response = await _call(client, cleartext, deployment.public_id, worker, monkeypatch)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["output"]) == ("succeeded", {"answer": "Hello from the worker"})
    [(cfg, messages)] = seen
    assert messages == BODY["input"]["messages"]
    assert cfg.org_context is not None
    [job] = await _jobs()
    run = await _run()
    assert job.state == "succeeded"
    # References only: the worker read the messages back from the accepted run.
    assert job.payload == {
        "api_run_id": str(run.id),
        "native": True,
        "external_user": "external-user-1",
    }
    assert job.idempotency_key == str(run.id)
    audit = await db.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "agent_api.run_wait", AuditEvent.target_id == body["id"]
        )
    )
    assert audit is not None and audit.outcome == "success"


async def test_a_worker_failure_is_the_error_the_request_always_gave(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    _invoke(monkeypatch, ValidationError("AGENT_API_TEST_FAILURE", "test failure"))
    worker = await _worker()

    response = await _call(client, cleartext, deployment.public_id, worker, monkeypatch)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "AGENT_API_TEST_FAILURE"
    run = await _run()
    assert (run.status, run.error_code, run.error_message) == (
        "failed",
        "AGENT_API_TEST_FAILURE",
        "test failure",
    )
    [job] = await _jobs()
    assert (job.state, job.attempts) == ("succeeded", 1)  # reported, never retried


async def test_an_unexpected_failure_is_a_plain_500(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    _invoke(monkeypatch, RuntimeError("provider detail"))
    worker = await _worker()

    response = await _call(client, cleartext, deployment.public_id, worker, monkeypatch)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "AGENT_API_RUN_FAILED"
    assert "provider detail" not in response.text
    assert (await _run()).status == "failed"


async def test_a_long_run_answers_as_running_and_is_read_later(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _invoke(monkeypatch)
    worker = await _worker()
    monkeypatch.setattr(settings, "agent_api_wait_seconds", 1)

    response = await _call(client, cleartext, deployment.public_id, None, monkeypatch)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["output"], body["error"]) == ("pending", None, None)
    assert seen == []

    assert await worker.run_once() == 1
    await worker.drain()
    later = await client.get(
        f"/v1/runs/{body['id']}", headers={"Authorization": f"Bearer {cleartext}"}
    )
    assert later.status_code == 200
    assert later.json()["output"] == {"answer": "Hello from the worker"}


async def test_a_run_that_began_is_not_started_again_by_the_next_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first worker called the model and died. The next one reports, calls nothing."""
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _invoke(monkeypatch)
    first, second = await _worker("runs-1"), await _worker("runs-2")
    monkeypatch.setattr(settings, "agent_api_wait_seconds", 1)
    response = await _call(client, cleartext, deployment.public_id, None, monkeypatch)
    assert response.json()["status"] == "pending"

    lease = {API_JOB: settings.chat_run_job_lease_seconds}
    async with TestSession() as other:
        claim = await service.claim(other, worker_id=first.worker_id, types=(API_JOB,), lease=lease)
        assert claim is not None
        run = (await other.scalars(select(AgentApiRun))).one()
        run.status = "running"  # what the first worker's execution recorded
        job = await other.get(Job, claim.job_id)
        assert job is not None
        job.lease_until = service.now() - timedelta(seconds=1)
        await other.commit()

    assert await second.run_once() == 1
    await second.drain()

    assert seen == []
    [job] = await _jobs()
    assert (job.state, job.attempts) == ("succeeded", 2)
    assert job.result == {"status": "running", "repeated": True}


async def test_a_key_revoked_after_acceptance_ends_the_run(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_api.service import utc_now_naive

    _agent, deployment, key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _invoke(monkeypatch)
    worker = await _worker()
    monkeypatch.setattr(settings, "agent_api_wait_seconds", 1)
    response = await _call(client, cleartext, deployment.public_id, None, monkeypatch)
    assert response.json()["status"] == "pending"

    async with TestSession() as other:
        stored = await other.get(AgentApiKey, key.id)
        assert stored is not None
        stored.revoked_at = utc_now_naive()
        await other.commit()
    assert await worker.run_once() == 1
    await worker.drain()

    assert seen == []
    run = await _run()
    assert run.status == "failed" and run.error_code is not None
    [job] = await _jobs()
    assert job.result is not None and job.result["status"] == "failed"


async def test_a_run_waiting_for_a_worker_counts_against_the_company_limit(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.h06_support import set_tenant_limits

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _invoke(monkeypatch)
    await _worker()
    await set_tenant_limits(db, concurrent_run_limit=1)
    monkeypatch.setattr(settings, "agent_api_wait_seconds", 1)
    first = await _call(client, cleartext, deployment.public_id, None, monkeypatch)
    assert first.json()["status"] == "pending"  # accepted, not started: it holds the slot

    second = await _call(client, cleartext, deployment.public_id, None, monkeypatch)

    assert second.status_code == 429, second.text
    assert second.json()["error"]["code"] == "quota_exceeded"
    assert len(await _jobs()) == 1
    assert seen == []
