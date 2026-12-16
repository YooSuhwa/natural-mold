"""A blocking Agent API run handed to a run worker: same answers, executed once."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import API_JOB
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.dependencies import get_db
from app.exceptions import ValidationError
from app.jobs import registry, service
from app.jobs.worker import Worker
from app.models.agent_api import AgentApiKey, AgentApiRun, AgentDeployment
from app.models.audit_event import AuditEvent
from app.models.conversation_run import ConversationRun
from app.models.daily_spend_user import DailySpendUser
from app.models.job import Job
from app.models.mcp_tool import AgentMcpToolLink
from app.models.organization import OrganizationMember
from app.tenancy import limits
from tests.authz.d04_support import add_server
from tests.conftest import TEST_USER_ID, TestSession
from tests.job_wait_helpers import waiting_for_job
from tests.test_agent_runtime_public_api import (
    _seed_deployed_agent_with_key as seed_deployed_agent_with_key,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("legacy_run_executor")]
INVOKE = "app.agent_api.runtime_service.execute_agent_invoke"
BODY = {"input": {"messages": [{"role": "user", "content": "Hi"}]}, "user": "external-user-1"}


@pytest.fixture(autouse=True)
def _worker_mode(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)
    site.forget_workers()
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    yield
    site.forget_workers()
    registry._TYPES.clear()
    registry._TYPES.update(saved)


async def _worker(name: str = "runs-1") -> Worker:
    worker = Worker(worker_id=name, concurrency=2, maker=TestSession, types=(API_JOB,))
    await worker._beat_worker()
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


async def test_direct_wait_releases_the_request_transaction_during_the_model_call(
    client: AsyncClient, test_app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setitem(test_app.dependency_overrides, get_db, lambda: db)
    request_transactions: list[bool] = []

    async def model(*_args: object, **_kwargs: object) -> str:
        request_transactions.append(db.in_transaction())
        return "direct answer"

    monkeypatch.setattr(INVOKE, model)
    response = await client.post(
        "/v1/runs/wait",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": deployment.public_id, **BODY},
    )

    assert request_transactions == [False]
    assert response.status_code == 200, response.text
    assert response.json()["output"] == {"answer": "direct answer"}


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
    assert job.payload == {
        "api_run_id": str(run.id),
        "native": True,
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
    assert (job.state, job.attempts) == ("succeeded", 1)


async def test_a_worker_failure_shows_the_key_owner_what_they_may_see(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 1-2: the request publishes a worker's connection requirement for the key's
    owner, who may view their agent's configuration, so an item another user must fix
    keeps its resource id and tool names."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    server, mcp_tool = await add_server(db, owner=TEST_USER_ID)
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    await db.commit()
    item = requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=server.id,
        resource_name="Docs",
        subject_user_id=uuid.uuid4(),
        requester_user_id=TEST_USER_ID,
        connect_kind="oauth",
        tool_names=["docs_search"],
        credential_id=uuid.uuid4(),
        definition_key="mcp_oauth2",
    )
    _invoke(monkeypatch, run_resolution.subject_mismatch(reason="shared_unusable", connection=item))
    worker = await _worker()

    response = await _call(client, cleartext, deployment.public_id, worker, monkeypatch)

    assert response.status_code == 422, response.text
    [public] = response.json()["error"]["details"]["connection"]["requirements"]
    assert (public["reason"], public["fixable_by"]) == ("owner_repair", "owner")
    assert public["resource"]["id"] == item["resource"]["id"]
    assert public["tool_names"] == ["docs_search"]
    assert public["connect"]["credential_id"] is None
    assert "subject_user_id" not in public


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
        run.status = "running"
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
    assert first.json()["status"] == "pending"

    second = await _call(client, cleartext, deployment.public_id, None, monkeypatch)

    assert second.status_code == 429, second.text
    assert second.json()["error"]["code"] == "quota_exceeded"
    assert len(await _jobs()) == 1
    assert seen == []


async def test_denied_member_spend_can_be_read_without_accepting_a_physical_run(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, deployment, _, cleartext = await seed_deployed_agent_with_key(db)
    from tests.authz.h03_support import ME
    from tests.authz.unit_scope_fixture import ensure_unit_scope

    await ensure_unit_scope(db, ME)
    member = await db.get_one(OrganizationMember, (agent.org_id, agent.user_id))
    member.weekly_spend_limit = Decimal(0)
    await db.commit()
    limits.reset_cache()
    seen = _invoke(monkeypatch)
    await _worker()
    result = await client.post(
        "/v1/runs/wait",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": deployment.public_id, **BODY},
    )
    assert result.status_code == 429, result.text
    error = result.json()["error"]
    assert error["code"] == "quota_exceeded" and error["details"]["kind"] == "weekly_spend"
    read = await client.get(
        f"/v1/runs/{error['details']['run_id']}", headers={"Authorization": f"Bearer {cleartext}"}
    )
    assert read.status_code == 200, read.text
    assert (read.json()["status"], read.json()["error"]["code"]) == ("failed", "quota_exceeded")
    assert (await _run()).conversation_run_id is None
    assert await db.scalar(select(ConversationRun.id)) is None
    assert await db.scalar(select(DailySpendUser.id)) is None
    assert await _jobs() == [] and seen == []
    limits.reset_cache()


async def test_the_run_is_not_accepted_when_its_job_cannot_be_issued(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One transaction: a run without its job would never be started by anyone."""
    from app.agent_api import run_jobs

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    _invoke(monkeypatch)
    await _worker()

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("the queue is unavailable")

    monkeypatch.setattr(run_jobs, "enqueue_wait", broken)
    with pytest.raises(RuntimeError):
        await client.post(
            "/v1/runs/wait",
            headers={"Authorization": f"Bearer {cleartext}"},
            json={"agent_id": deployment.public_id, **BODY},
        )

    async with TestSession() as other:
        assert (await other.scalars(select(AgentApiRun))).all() == []
    assert await _jobs() == []


async def test_a_compatible_call_never_answers_with_an_unfinished_run(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The compatible endpoints cannot be read later: an empty 200 would look like an answer."""
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    _invoke(monkeypatch)
    await _worker()
    monkeypatch.setattr(settings, "agent_api_wait_seconds", 1)

    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={
            "model": deployment.public_id,
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )

    assert response.status_code == 504, response.text
    assert response.json()["error"]["code"] == "AGENT_API_RUN_TIMEOUT"


@pytest.mark.parametrize("deployment_still_active", [True, False])
async def test_a_run_whose_workers_left_is_taken_back_by_the_request(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    deployment_still_active: bool,
) -> None:
    from sqlalchemy import delete

    from app.conversation_runs import lifecycle
    from app.models.job import JobWorker

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _invoke(monkeypatch, "Hello from the request")
    await _worker()
    monkeypatch.setattr(lifecycle, "_TAKE_BACK_SECONDS", 0.2)
    waiting = waiting_for_job(monkeypatch)
    request = asyncio.create_task(
        client.post(
            "/v1/runs/wait",
            headers={"Authorization": f"Bearer {cleartext}"},
            json={"agent_id": deployment.public_id, **BODY},
        )
    )
    await asyncio.wait_for(waiting.wait(), 10)
    async with TestSession() as other:
        await other.execute(delete(JobWorker))
        if not deployment_still_active:
            stored = await other.get(AgentDeployment, deployment.id)
            assert stored is not None
            stored.status = "disabled"
        await other.commit()
    site.forget_workers()

    response = await asyncio.wait_for(request, 20)

    if deployment_still_active:
        assert response.status_code == 200, response.text
        assert response.json()["output"] == {"answer": "Hello from the request"}
        assert len(seen) == 1
    else:
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "AGENT_DEPLOYMENT_NOT_FOUND"
        assert (await _run()).status == "failed"
        assert seen == []
    [job] = await _jobs()
    assert job.state == "canceled"


async def test_a_thread_call_is_executed_by_the_worker_too(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _invoke(monkeypatch, "Thread answer")
    worker = await _worker()
    headers = {"Authorization": f"Bearer {cleartext}"}
    thread = (
        await client.post(
            "/v1/threads",
            headers=headers,
            json={"agent_id": deployment.public_id, "user": "thread-user"},
        )
    ).json()
    waiting = waiting_for_job(monkeypatch)
    request = asyncio.create_task(
        client.post(
            f"/v1/threads/{thread['id']}/runs/wait",
            headers=headers,
            json={"agent_id": deployment.public_id, "input": BODY["input"]},
        )
    )
    await asyncio.wait_for(waiting.wait(), 10)
    assert await worker.run_once() == 1
    await worker.drain()
    response = await asyncio.wait_for(request, 10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["thread_id"], body["output"]) == (thread["id"], {"answer": "Thread answer"})
    assert len(seen) == 1
    [job] = await _jobs()
    run = await _run()
    assert job.resource_id == str(run.conversation_run_id)


async def test_a_stopped_run_ends_its_job_at_once(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import conversation_run_worker

    tasks = conversation_run_worker.RunTaskRegistry(worker_instance_id="runs-1")
    conversation_run_worker.reset_run_task_registry_for_tests(tasks)
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    release = asyncio.Event()

    async def blocked(*_: Any, **__: Any) -> str:
        await release.wait()
        return "too late"

    monkeypatch.setattr(INVOKE, blocked)
    worker = await _worker()
    waiting = waiting_for_job(monkeypatch)
    request = asyncio.create_task(
        client.post(
            "/v1/runs/wait",
            headers={"Authorization": f"Bearer {cleartext}"},
            json={"agent_id": deployment.public_id, **BODY},
        )
    )
    await asyncio.wait_for(waiting.wait(), 10)
    assert await worker.run_once() == 1
    for _ in range(200):
        if tasks.active_run_ids():
            break
        await asyncio.sleep(0.02)
    [run_id] = tasks.active_run_ids()

    tasks.request_cancel(run_id, reason="stop")
    await asyncio.wait_for(worker.drain(), 10)
    response = await asyncio.wait_for(request, 10)

    [job] = await _jobs()
    assert job.state == "succeeded"
    assert job.result is not None and job.result["stopped"] is True
    assert response.status_code == 200, response.text
    assert response.json()["status"] == job.result["status"] != "succeeded"


async def test_cancel_before_a_worker_slot_releases_the_blocking_request(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.conversation_run import ConversationRun
    from app.services.conversation_run_service import request_cancel_run, transition_run

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    await _worker()
    entered = waiting_for_job(monkeypatch)
    request = asyncio.create_task(
        client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {cleartext}"},
            json={"model": deployment.public_id, "messages": BODY["input"]["messages"]},
        )
    )
    await asyncio.wait_for(entered.wait(), 10)
    async with TestSession() as other:
        run = (await other.scalars(select(ConversationRun).with_for_update())).one()
        assert run.status == "queued" and run.worker_instance_id is None
        await request_cancel_run(other, run)
        await transition_run(other, run, "canceled", allow_workerless_cancellation_ack=True)
        await other.commit()

    response = await asyncio.wait_for(request, 5)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AGENT_API_RUN_CANCELED"
    [job] = await _jobs()
    assert (job.state, job.result, job.attempts) == ("succeeded", {"status": "canceled"}, 0)
