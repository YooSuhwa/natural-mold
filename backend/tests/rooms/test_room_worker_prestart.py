"""A Room permission can change after worker hydration but before it claims the run."""

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from app.dependencies import CurrentUser
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.organization import Tenant
from app.models.room_work import RoomRequest
from app.services import conversation_run_worker as worker
from app.services import prepared_conversation_start as prepared
from app.services.prepared_conversation_executor import PreparedRunner
from tests.authz.d04_support import Unavailable
from tests.authz.run_fixture_config import run_fixture_config
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@pytest.mark.parametrize("prepared_lease", [False, True], ids=["legacy", "lease"])
@pytest.mark.parametrize("change", ["disabled", "outage", "revoked", "budget"])
async def test_worker_rechecks_room_before_start(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str, prepared_lease: bool
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.status = "queued"
    await db.commit()
    service = direct_work_authz(rows.room, [rows.agent])
    await bind_request_authz(service)
    cfg = await run_fixture_config(rows.run.id, TestSession)
    cfg.org_context = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=service)
    await db.commit()
    calls: list[Any] = []

    async def executor(*args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        calls.append(args)
        yield ""

    original = prepared.start_owned_run
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared_lease)
    if prepared_lease:
        monkeypatch.setattr(
            "app.services.prepared_conversation_executor._known_runners",
            lambda: {executor: PreparedRunner(langgraph=True, resume=False)},
        )

    async def after_hydration(*args: Any, **kwargs: Any) -> prepared.PreparedRunStart:
        if change == "disabled":
            async with TestSession() as admin:
                tenant = await admin.get(Tenant, rows.actor.tenant_id)
                assert tenant is not None
                tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
                await admin.commit()
        elif change == "outage":
            await bind_request_authz(AuthzService(Unavailable(), mode="enforce"))
        elif change == "budget":
            async with TestSession() as admin:
                request = await admin.get(RoomRequest, rows.request.id)
                assert request is not None
                request.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
                await admin.commit()
        else:
            await bind_request_authz(AuthzService(FakeAuthz(), mode="enforce"))
        return await original(*args, **kwargs)

    monkeypatch.setattr(prepared, "start_owned_run", after_hydration)
    registry = worker.RunTaskRegistry(worker_instance_id="room-worker")
    stream = await worker.start_conversation_run(
        run_id=rows.run.id,
        conversation_id=rows.conversation.id,
        cfg=cfg,
        user=CurrentUser(
            id=rows.actor.user_id,
            email="person@example.invalid",
            name="Person",
            is_super_user=False,
        ),
        input_payload={"messages": [{"role": "user", "content": "Fixture"}]},
        moldy_source="chat",
        executor_fn=executor,
        registry=registry,
    )
    task = registry.get(rows.run.id)
    assert task is not None
    await task
    await db.refresh(rows.run)
    await db.refresh(rows.assignment)
    assert not calls and rows.run.runtime_materialized_at is None
    assert rows.run.worker_instance_id is None and rows.run.started_at is None
    if change == "revoked":
        assert (rows.run.status, rows.run.error_code) == ("failed", "authority_revoked")
        assert rows.assignment.status == "rejected"
    elif change == "budget":
        assert (rows.run.status, rows.run.error_code) == ("failed", "room_budget_elapsed")
        assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "budget")
    else:
        assert rows.run.status == "queued" and rows.run.error_code is None
        assert rows.assignment.status == "running" and rows.input.status == "claimed"
        assert not stream.broker.published_count and stream.broker.error is None
        tenant = await db.get(Tenant, rows.actor.tenant_id)
        assert tenant is not None
        tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
        await db.commit()
        await bind_request_authz(service)
        target = worker._execution_target(rows.run.id, rows.conversation.id, cfg)
        adopted, started = await worker._transition_to_running(target, worker_instance_id="retry")
        assert started and adopted is not None and adopted.id == rows.run.id
        assert adopted.status == "running" and adopted.worker_instance_id == "retry"
        assert adopted.owner_generation == 1 and adopted.owner_token
        assert adopted.recovery_runtime_digest is None
