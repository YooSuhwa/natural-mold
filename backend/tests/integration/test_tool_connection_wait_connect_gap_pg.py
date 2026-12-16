"""A connection made while a checkpoint wait is being saved still resumes the run (S05, 3-A1),
on real PostgreSQL.

Another tab connects a key saved long before the run while the recording transaction is
open: the connection's check request cannot see the uncommitted wait, and the recording
has already looked for changes. The check job's first check must still resume the run
once. The lane of ``test_tool_connection_wait_checkpoint_pg`` stubs the requirement check
(connected) and spies the launch of the accepted resume run.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import anyio
import pytest

from app import scheduler_tool_connection_waits as job
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.credential import Credential
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.services import tool_connection_wait_open as wait_open
from app.services import tool_connection_waits as wait_service
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.integration.test_tool_connection_wait_checkpoint_pg import _auth, _Lane

pytestmark = pytest.mark.integration


async def _old_key(lane: _Lane) -> uuid.UUID:
    """The user's key, last changed well before the run started."""
    async with lane.sessions() as db:
        run = await db.get_one(ConversationRun, lane.run_id)
        key = Credential(
            user_id=lane.user_id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            scope="personal",
            definition_key="http_bearer",
            name="Docs key",
            data_encrypted="x",
            key_id="k1",
            status="active",
        )
        db.add(key)
        await db.flush()
        key.updated_at = (run.started_at or run.created_at) - timedelta(hours=1)
        await db.commit()
        return key.id


@pytest.mark.asyncio
async def test_a_key_connected_while_the_wait_is_saved_resumes_the_run_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane = _Lane(monkeypatch)
    try:
        await lane.seed(_auth())
        key_id = await _old_key(lane)
        connected = anyio.Event()
        lane.pause(wait_open, "changed_since_start", until=(connected,))
        recorded: list[uuid.UUID | None] = []

        async def record() -> None:
            recorded.append(await lane.record())

        async def other_tab() -> None:
            await lane.entered.wait()
            async with lane.sessions() as db:
                db.add(
                    ResourceCredentialBinding(
                        org_id=TEST_ORG_ID,
                        tenant_id=TEST_TENANT_ID,
                        user_id=lane.user_id,
                        resource_type="mcp_server",
                        resource_id=uuid.UUID(int=7),
                        credential_id=key_id,
                    )
                )
                await db.commit()
                await wait_service.request_checks_after_change(
                    db,
                    tenant_id=TEST_TENANT_ID,
                    credential_id=key_id,
                    user_id=lane.user_id,
                    org_id=TEST_ORG_ID,
                )
            connected.set()

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(record)
                task_group.start_soon(other_tab)

        assert lane.bound_reached == [False]
        [wait_id] = await lane.waits()
        assert recorded == [wait_id]
        lane.wait_id = wait_id
        saved = await lane.wait()
        assert (saved.status, saved.check_seq) == ("verifying", 0)
        assert utc_now_naive() < saved.expires_at

        await job.check_due_tool_connection_waits()
        await job.check_due_tool_connection_waits()

        [resumed] = await lane.resume_runs()
        done = await lane.wait()
        assert (done.status, done.continuation, done.continuation_run_id) == (
            "released",
            "resumed",
            resumed.id,
        )
        assert lane.launched == [resumed.id]
        await job.check_due_tool_connection_waits()
        assert len(await lane.resume_runs()) == 1
    finally:
        await lane.engine.dispose()
