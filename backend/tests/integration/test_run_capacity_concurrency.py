"""Concurrent admissions on different agents must share the company's last run slot."""

import asyncio

import pytest
from sqlalchemy import select, text, update

from app.exceptions import AppError
from app.models.organization import Tenant
from app.services.agent_execution_owner import OwnedExecutionRequest, accept_owned_execution
from app.tenancy.limit_capacity import active_run_count
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.integration.test_approval_recording_order import wait_for_pg_block
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("commit", [True, False], ids=["confirmed", "rolled-back"])
async def test_competing_admission_observes_the_first_transaction_outcome(commit: bool) -> None:
    sessions, engine = _postgres_session_factory()
    try:
        requests = []
        for _ in range(2):
            user, agent, room = await _seed_conversation(sessions)
            requests.append(OwnedExecutionRequest(room, agent, unit_context(user), "chat", None))
        async with sessions() as setup:
            previous = await setup.scalar(select(Tenant.limits).where(Tenant.id == TEST_TENANT_ID))
            used = await active_run_count(setup, TEST_TENANT_ID)
            await setup.execute(
                update(Tenant)
                .where(Tenant.id == TEST_TENANT_ID)
                .values(limits={**(previous or {}), "concurrent_run_limit": used + 1})
            )
            await setup.commit()

        try:
            async with sessions() as first, sessions() as second, engine.connect() as probe:
                first_pid = await first.scalar(text("SELECT pg_backend_pid()"))
                second_pid = await second.scalar(text("SELECT pg_backend_pid()"))
                assert first_pid is not None and second_pid is not None
                await accept_owned_execution(first, requests[0])
                contender = asyncio.create_task(accept_owned_execution(second, requests[1]))
                try:
                    await wait_for_pg_block(probe, second_pid, first_pid, contender.done)
                    if commit:
                        await first.commit()
                        with pytest.raises(AppError) as refused:
                            await contender
                        assert (refused.value.status, refused.value.code) == (429, "quota_exceeded")
                    else:
                        await first.rollback()
                        assert (await contender).run_id
                        await second.commit()
                finally:
                    await first.rollback()
                    await asyncio.gather(contender, return_exceptions=True)
            async with sessions() as check:
                assert await active_run_count(check, TEST_TENANT_ID) == used + 1
        finally:
            async with sessions() as restore:
                await restore.execute(
                    update(Tenant).where(Tenant.id == TEST_TENANT_ID).values(limits=previous)
                )
                await restore.commit()
    finally:
        await engine.dispose()
