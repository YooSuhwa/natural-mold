"""The supervisor reconciles an unattended pause with the durable commit outcome."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import recording, service
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.services import agent_execution_runtime
from tests.authz.agent_execution_runtime_fixture import runtime_request, seed_runtime_run
from tests.authz.g03_support import approval_payload
from tests.conftest import TestSession


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [False, True], ids=["rollback", "lost-ack"])
async def test_pause_commit_failure(monkeypatch: pytest.MonkeyPatch, committed: bool) -> None:
    run, agent, conversation = await seed_runtime_run()
    request = runtime_request(run, agent, conversation)
    registry = agent_execution_runtime.get_run_task_registry()
    record = recording._record_requests
    failed_commit = asyncio.Event()
    calls = 0

    async def inject(db: AsyncSession, *args: Any, **kwargs: Any) -> list[ApprovalRequest]:
        rows = await record(db, *args, **kwargs)
        commit = db.commit

        async def fail() -> None:
            if committed:
                await commit()
            raise ConnectionError("approval commit acknowledgement lost")

        monkeypatch.setattr(db, "commit", fail)
        return rows

    monkeypatch.setattr(recording, "_record_requests", inject)

    async def operation() -> None:
        nonlocal calls
        calls += 1
        try:
            await recording.pause(
                run_id=run.id,
                context=request.context,
                interrupts=[service.PendingInterrupt("interrupt", approval_payload())],
                origin=service.RunOrigin(),
                secret_values=(),
            )
        except ConnectionError:
            failed_commit.set()
            if not committed:
                # Hold the owner in error handling and cancel it before it can exit.
                await asyncio.Event().wait()
            raise

    task = asyncio.create_task(agent_execution_runtime.run_owned_execution(request, operation))
    try:
        await asyncio.wait_for(failed_commit.wait(), 2)
        if committed:
            with pytest.raises(ConnectionError, match="acknowledgement lost"):
                await task
        else:
            assert registry.request_cancel(run.id, reason="stop")
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert calls == 1
    assert registry.get(run.id) is None
    async with TestSession() as db:
        row = await db.get(ConversationRun, run.id)
        assert row is not None and row.status == ("interrupted" if committed else "canceled")
        assert len((await db.scalars(select(ApprovalRequest.id))).all()) == int(committed)
