"""A streaming Agent API reader sees committed output from a separately claimed run."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import pytest
from sqlalchemy import literal_column, select

from app.agent_api import run_jobs, runtime_service
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import API_JOB
from app.jobs import service
from app.jobs.worker import Worker
from app.models.agent_api import AgentApiRun
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.models.message_event import MessageEventChunk
from app.routers.agent_runtime_api import _run_stream_response
from app.schemas.agent_api import AgentRunInput, AgentRunRequest
from tests.authz.agent_lifecycle_fixture import registered_lifecycle_fixture
from tests.integration.agent_lifecycle_api_native_support import native_api_harness

pytestmark = pytest.mark.integration


async def test_stream_tail_and_run_completion_share_one_visible_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with (
        registered_lifecycle_fixture(monkeypatch) as fixture,
        native_api_harness(fixture, monkeypatch) as harness,
    ):
        release = asyncio.Event()

        async def model(*_args: object, **_kwargs: object) -> AsyncGenerator[str, None]:
            yield 'event: content_delta\ndata: {"content":"first"}\n\n'
            await release.wait()
            yield 'event: content_delta\ndata: {"content":"tail"}\n\n'

        issue = run_jobs.Handoff.issue

        async def observe_admission(handoff: run_jobs.Handoff, run: AgentApiRun) -> None:
            await issue(handoff, run)
            async with fixture.sessions() as observer:
                assert await observer.get(AgentApiRun, run.id) is None
                assert await observer.get(ConversationRun, run.conversation_run_id) is None
                assert (
                    await observer.scalar(
                        select(Job.id).where(Job.resource_id == str(run.conversation_run_id))
                    )
                    is None
                )

        monkeypatch.setattr(run_jobs.Handoff, "issue", observe_admission)
        monkeypatch.setattr(runtime_service, "execute_agent_stream", model)
        monkeypatch.setattr(run_jobs, "async_session", fixture.sessions)
        monkeypatch.setattr(settings, "chat_run_execution", "worker")
        worker = Worker(maker=fixture.sessions, types=(API_JOB,), concurrency=1)
        await worker._beat_worker()  # noqa: SLF001 - announce the test worker before admission
        site.forget_workers()
        xmin = literal_column("xmin::text")
        try:
            async with fixture.sessions() as db:
                response = await _run_stream_response(
                    request=AgentRunRequest(
                        agent_id=harness.deployment.public_id,
                        input=AgentRunInput(messages=[{"role": "user", "content": "stream"}]),
                    ),
                    db=db,
                    principal=harness.principal,
                    thread_id=None,
                )
                body = response.body_iterator
                assert isinstance(body, AsyncGenerator)
                opening = str(await anext(body))
                assert opening.startswith("event: run_start")
                public_id = json.loads(opening.split("data: ", 1)[1])["run_id"]
                async with fixture.sessions() as reader:
                    run, admitted = (
                        await reader.execute(
                            select(AgentApiRun, xmin).where(AgentApiRun.public_id == public_id)
                        )
                    ).one()
                    run_id = run.conversation_run_id
                    assert run_id is not None
                    assert (
                        await reader.scalar(
                            select(xmin)
                            .select_from(ConversationRun)
                            .where(ConversationRun.id == run_id)
                        )
                        == admitted
                    )
                    job = (
                        await reader.execute(select(Job).where(Job.resource_id == str(run_id)))
                    ).scalar_one()
                    # Other test fixtures can leave jobs behind in the same disposable lane.
                    job.run_after = datetime(1970, 1, 1, tzinfo=UTC)
                    await reader.commit()
                assert await worker.run_once() == 1
                async with asyncio.timeout(10):
                    assert '"delta":"first"' in str(await anext(body))
                    async with fixture.sessions() as reader:
                        assert (
                            await reader.scalar(
                                select(ConversationRun.status).where(ConversationRun.id == run_id)
                            )
                            == "running"
                        )
                    release.set()
                    remaining = [str(frame) async for frame in body]
                assert len(remaining) == 2
                assert '"delta":"tail"' in remaining[0] and "event: run_end" in remaining[1]
            await worker.drain()
            async with fixture.sessions() as reader:
                terminal = await reader.scalar(
                    select(xmin)
                    .select_from(ConversationRun)
                    .where(ConversationRun.id == run_id, ConversationRun.status == "completed")
                )
                chunks = await reader.execute(
                    select(MessageEventChunk.events, xmin).where(
                        MessageEventChunk.assistant_msg_id == str(run_id)
                    )
                )
                closing = [
                    tx for events, tx in chunks if any(e["event"] == "run_finished" for e in events)
                ]
                assert terminal is not None and closing == [terminal]
        finally:
            release.set()
            await worker.drain()
            async with fixture.sessions() as db:
                await service.forget_worker(db, worker.worker_id)
            site.forget_workers()
