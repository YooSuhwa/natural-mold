"""Admission, delivery and cleanup of a worker command on independent FORCE RLS connections."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.conversation_runs import commands, jobs
from app.database import ShieldedAsyncSession, tenant_session
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.models.organization import Tenant
from app.security import cipher
from app.services import conversation_run_service, trace_storage
from app.services.agent_execution_owner import OwnedExecutionRequest, accept_owned_execution
from tests.authz.execution_gateway_testkit import GatewayGraph, seed_graph
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab

pytestmark = pytest.mark.integration

type Companies = tuple[async_sessionmaker[ShieldedAsyncSession], GatewayGraph, GatewayGraph]


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


@pytest.fixture
async def companies(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Companies]:
    app = create_async_engine(async_url(lab.app_url))
    admin = create_async_engine(async_url(lab.admin_url))
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "tenant_data_keys_enabled", True)
    try:
        async with AsyncSession(admin, expire_on_commit=False) as seed:
            owner = await seed_graph(seed)
            foreign = await seed_graph(seed)
        yield (
            async_sessionmaker(app, class_=ShieldedAsyncSession, expire_on_commit=False),
            owner,
            foreign,
        )
    finally:
        await app.dispose()
        await admin.dispose()


async def _accept_edit(
    db: AsyncSession, owner: GatewayGraph, conversation_id: UUID
) -> tuple[UUID, UUID, UUID]:
    accepted = await accept_owned_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=conversation_id,
            root_agent_id=owner.agent_id,
            context=owner.context,
            source="chat",
            run_source="edit",
            store_private_command=True,
            input_preview=None,
        ),
    )
    run = await db.get(ConversationRun, accepted.run_id)
    assert run is not None
    command = await commands.store_fork(
        db,
        owner.context,
        run,
        input_payload={"messages": [{"role": "user", "content": "correct the draft"}]},
        checkpoint_id="before-edit",
    )
    job = await jobs.enqueue_stored_run(db, owner.context, run.id)
    return run.id, command.id, job.id


async def test_company_command_and_trace_become_visible_only_after_commit(
    companies: Companies,
) -> None:
    maker, owner, foreign = companies
    conversation = owner.conversation_ids[0]
    async with tenant_session(owner.context, maker=maker) as writer:
        run_id, input_id, job_id = await _accept_edit(writer, owner, conversation)
        async with tenant_session(owner.context, maker=maker) as reader:
            assert await reader.get(ConversationRun, run_id) is None
            assert await reader.get(ConversationRunInput, input_id) is None
            assert await reader.get(Job, job_id) is None
            await writer.commit()
            command = await reader.get(ConversationRunInput, input_id)
            job = await reader.get(Job, job_id)
            assert command is not None and job is not None
            assert job.payload == {"run_id": str(run_id), "input_id": str(input_id)}
            blob = command.input_payload["sealed"]
            assert isinstance(blob, str) and cipher.blob_version(blob) == 2
            decoded = await commands.load_command(reader, owner.context, command, run_id)
            assert decoded.payload == {
                "input": {"messages": [{"role": "user", "content": "correct the draft"}]}
            }
        async with tenant_session(foreign.context, maker=maker) as other:
            assert await other.get(ConversationRun, run_id) is None
            assert await other.get(ConversationRunInput, input_id) is None
            assert await other.get(Job, job_id) is None

    trace_id = str(run_id)
    async with tenant_session(owner.context, maker=maker) as writer:
        frame = {"id": "1", "event": "content_delta", "data": {"text": "updated draft"}}
        await trace_storage.append_events(
            writer, conversation_id=conversation, assistant_msg_id=trace_id, events_chunk=[frame]
        )
        async with tenant_session(owner.context, maker=maker) as reader:
            assert await trace_storage.get_trace_by_msg_id(reader, trace_id) is None
            await writer.commit()
            trace = await trace_storage.get_trace_by_msg_id(reader, trace_id)
            assert trace is not None and trace.events == [frame]
    async with tenant_session(foreign.context, maker=maker) as other:
        assert await trace_storage.get_trace_by_msg_id(other, trace_id) is None

    async with tenant_session(owner.context, maker=maker) as worker:
        claimed = await worker.get(ConversationRun, run_id, with_for_update=True)
        assert claimed is not None
        await conversation_run_service.transition_run(worker, claimed, "running")
        await conversation_run_service.transition_run(worker, claimed, "completed")
        await worker.commit()
    async with tenant_session(owner.context, maker=maker) as reader:
        stored = await reader.get(ConversationRunInput, input_id)
        assert stored is not None and stored.input_payload == {}


async def test_first_commands_share_no_uncommitted_company_key(
    companies: Companies, lab: RlsLab
) -> None:
    maker, owner, _ = companies
    context = owner.context
    async with tenant_session(context, maker=maker) as first:
        first_run, first_input, first_job = await _accept_edit(
            first, owner, owner.conversation_ids[0]
        )
        acquired = asyncio.Event()
        backend_pid = 0

        async def admit_next() -> tuple[UUID, UUID, UUID]:
            nonlocal backend_pid
            async with tenant_session(context, maker=maker) as second:
                backend_pid = await second.scalar(text("select pg_backend_pid()"))
                acquired.set()
                ids = await _accept_edit(second, owner, owner.conversation_ids[1])
                await second.commit()
                return ids

        async with asyncio.TaskGroup() as group:
            task = group.create_task(admit_next())
            await acquired.wait()
            async with asyncio.timeout(10):
                with lab.admin.connect() as monitor:
                    while not monitor.scalar(  # noqa: ASYNC110 - observe a PostgreSQL lock wait
                        text("select cardinality(pg_blocking_pids(:pid))"), {"pid": backend_pid}
                    ):
                        await asyncio.sleep(0.01)
            # No key or command from this transaction can be reused after rollback.
            await first.rollback()
    run_id, input_id, _ = task.result()
    async with tenant_session(context, maker=maker) as reader:
        assert await reader.get(ConversationRun, first_run) is None
        assert await reader.get(ConversationRunInput, first_input) is None
        assert await reader.get(Job, first_job) is None
        queued = await reader.get(ConversationRunInput, input_id)
        assert queued is not None
        decoded = await commands.load_command(reader, context, queued, run_id)
        assert decoded.checkpoint_id == "before-edit"
        company = await reader.get(Tenant, context.tenant_id)
        assert company is not None
        keys = company.data_keys["keys"]
        assert isinstance(keys, dict) and len(keys) == 1
        failed = await reader.get(ConversationRun, run_id, with_for_update=True)
        assert failed is not None
        await conversation_run_service.transition_run(
            reader, failed, "failed", error_code="command_unavailable"
        )
        await reader.commit()
    async with tenant_session(context, maker=maker) as reader:
        cleared = await reader.get(ConversationRunInput, input_id)
        assert cleared is not None and cleared.input_payload == {}


async def test_committed_stream_grants_under_the_application_role(
    companies: Companies, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The normal read grants must succeed for their owner under FORCE RLS."""
    from sqlalchemy import select

    from app.agent_api import run_jobs, service
    from app.agent_api.access import require_stream_grant
    from app.agent_api.dependencies import ApiKeyPrincipal
    from app.authz.conversation_scope import conversation_read_predicate
    from app.exceptions import AppError
    from app.models.agent_api import AgentApiRun
    from app.schemas.agent_api import AgentApiKeyCreate, AgentDeploymentCreate

    maker, owner, foreign = companies
    async with tenant_session(owner.context, maker=maker) as writer:
        deployment = await service.create_deployment(
            writer, owner.context, AgentDeploymentCreate(agent_id=owner.agent_id)
        )
        key, _ = await service.create_api_key(
            writer,
            owner.context,
            AgentApiKeyCreate(name="reader", scopes=["stream"], deployment_ids=[deployment.id]),
        )
        conversation_id = owner.conversation_ids[0]
        run_id, _, _ = await _accept_edit(writer, owner, conversation_id)
        frame = {"id": "1", "event": "content_delta", "data": {"text": "owner-only frame"}}
        await trace_storage.append_events(
            writer,
            conversation_id=conversation_id,
            assistant_msg_id=str(run_id),
            events_chunk=[frame],
        )
        await writer.commit()
        envelope = AgentApiRun(
            deployment_id=deployment.id, conversation_id=conversation_id, conversation_run_id=run_id
        )
    monkeypatch.setattr(run_jobs, "async_session", maker)
    for actor in (owner, foreign):
        async with tenant_session(actor.context, maker=maker) as reader:
            grant = conversation_read_predicate(owner.conversation_ids[0], actor.context)
            assert grant is not None
            assert await reader.scalar(select(grant)) is (actor is owner)
            principal = ApiKeyPrincipal(key, actor.context.user_id, actor.context)
            if actor is owner:
                await require_stream_grant(reader, principal, deployment.id)
            else:
                with pytest.raises(AppError, match="Agent API key is invalid"):
                    await require_stream_grant(reader, principal, deployment.id)
        async with aclosing(run_jobs.stored_stream(principal, envelope)) as stream:
            if actor is owner:
                assert "owner-only frame" in await anext(stream)
            else:
                with pytest.raises(run_jobs.StreamFailed, match="Agent API key is invalid"):
                    await anext(stream)
