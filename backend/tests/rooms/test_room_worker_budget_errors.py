"""A protected worker can report an allowed room budget reason without exception text."""

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.conversation_gate.policy import GatePolicy
from app.database import tenant_session
from app.dependencies import CurrentUser
from app.models.room_work import RoomRequest
from app.services import conversation_run_execution, conversation_run_worker
from app.services.room_work_budget import RoomBudgetExceeded, check_room_call_budget
from tests.authz.run_fixture_config import run_fixture_config
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@pytest.mark.parametrize("known_reason", [True, False])
async def test_protected_worker_preserves_only_registered_room_budget_code(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    known_reason: bool,
) -> None:
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    rows = await seed_unit_room_execution(db)
    rows.run.status = "queued"
    await db.commit()
    context = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    await db.commit()
    cfg = await run_fixture_config(rows.run.id, TestSession)
    cfg.org_context = context
    cfg.conversation_gate = GatePolicy(rows.actor.tenant_id, "enforce")
    private = "synthetic-private-provider-message"

    async def refuse_start(**kwargs: Any) -> None:
        assert kwargs["cfg"].room_execution == context
        if known_reason:
            async with tenant_session(context, maker=TestSession) as runtime:
                current = await runtime.get_one(RoomRequest, rows.request.id)
                current.deadline_at = datetime.now(UTC) - timedelta(seconds=5)
                await runtime.flush()
                await check_room_call_budget(
                    runtime, room_id=rows.room.id, request_id=rows.request.id, run_id=rows.run.id
                )
            raise AssertionError("A request past its deadline reached the provider")
        raise RoomBudgetExceeded(private)

    async def unused(cfg: AgentConfig, _input: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        raise AssertionError("The worker started a rejected turn")
        yield ""  # pragma: no cover

    monkeypatch.setattr(conversation_run_execution, "prepare_owned_start", refuse_start)
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="room-budget-worker")
    stream = await conversation_run_worker.start_conversation_run(
        run_id=rows.run.id,
        conversation_id=rows.conversation.id,
        cfg=cfg,
        user=CurrentUser(id=context.user_id, name="Requester", email="requester@example.invalid"),
        input_payload={"messages": []},
        moldy_source="chat",
        executor_fn=unused,
        registry=registry,
    )
    task = registry.get(rows.run.id)
    assert task is not None
    await task
    await db.refresh(rows.run)
    await db.refresh(rows.assignment)
    assert rows.run.status == "failed"
    assert rows.run.error_code == ("room_budget_elapsed" if known_reason else "runtime_error")
    assert (rows.assignment.status, rows.assignment.wait_reason) == (
        ("waiting", "budget") if known_reason else ("failed", None)
    )
    assert private not in str((rows.run.error_message, rows.assignment.outcome, stream.error_sink))
    assert private not in caplog.text
