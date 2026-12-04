"""A Room model call must still carry its original authorized news connection at dispatch."""

from time import monotonic
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_news_access import (
    RoomNewsSelection,
    recheck_locked_news,
    require_room_news_selection,
)
from app.agent_runtime.room_news_connection import run_news_selection, selected_room_news
from app.agent_runtime.room_resource_connections import (
    capture_room_tool_connection,
)
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_scope import recheck_room_execution
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.tool import Tool
from app.services import conversation_run_worker
from app.services.conversation_run_owned_start import prepare_owned_start
from app.services.room_run_news_selection import bind_configured_room_news
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_native_connection_scope import _bind, _configuration, _linked_news


@pytest.mark.parametrize("change", ["none", "expired", "disabled", "different_run_pin"])
async def test_dispatch_rechecks_the_personal_binding_after_its_preflight(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    resource = await _linked_news(db, rows)
    credential = await _bind(db, rows, resource)
    cfg = await _configuration(db, rows)
    room = cfg.room_execution
    selected = selected_room_news(cfg.tools_config)
    assert room is not None and selected is not None
    assert selected == (resource.id, credential.id)
    handle = capture_room_tool_connection(cfg.tools_config[0])
    await bind_configured_room_news(db, rows.run, room, selected)
    await db.commit()

    await recheck_room_execution(db, room, before_model=True)
    await require_room_news_selection(db, room, RoomNewsSelection(*selected), plan=cfg.access_plan)
    # Simulate changes that became visible between preflight and acquisition of the
    # dispatch locks. Keep stale ORM objects in the first identity map to catch cached reads.
    if change == "expired":
        await db.execute(
            update(Credential)
            .where(Credential.id == credential.id)
            .values(status="expired")
            .execution_options(synchronize_session=False)
        )
    elif change == "disabled":
        await db.execute(
            update(Tool)
            .where(Tool.id == resource.id)
            .values(enabled=False)
            .execution_options(synchronize_session=False)
        )
    elif change == "different_run_pin":
        rows.run.metadata_json = {
            **(rows.run.metadata_json or {}),
            "room_connection_credential_id": str(uuid4()),
        }
        await db.flush()

    await acquire_execution_proof(db, room)
    if change in {"disabled", "different_run_pin"}:
        with pytest.raises(AppError):
            await recheck_locked_news(db, room, (handle,))
    else:
        await recheck_locked_news(db, room, (handle,))
    with pytest.raises(GateRejected):
        await bind_configured_room_news(db, rows.run, room, (resource.id, uuid4()), recovering=True)


@pytest.mark.parametrize("prepared", [False, True])
async def test_owned_worker_pins_news_before_the_guarded_graph_runs(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, prepared: bool
) -> None:
    from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared)
    monkeypatch.setattr(conversation_run_worker, "async_session", TestSession)
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    resource = await _linked_news(db, rows)
    credential = await _bind(db, rows, resource)
    rows.run.status = "queued"
    await db.commit()
    cfg = await _configuration(db, rows)
    room = cfg.room_execution
    assert room is not None and room.run_id is not None
    # The actual start path is responsible for resolving and binding its capability.
    cfg.tools_config = []
    user = CurrentUser(room.user_id, "requester@example.test", "Requester")
    payload = {"messages": [{"role": "user", "content": "Search for recent reports"}]}
    start, actual, _ = await prepare_owned_start(
        run_id=room.run_id,
        conversation_id=room.conversation_id,
        cfg=cfg,
        user=user,
        input_payload=payload,
        moldy_source="chat",
        executor_fn=execute_agent_stream_langgraph,
        attachment_ids=None,
        config_transform=None,
        worker_instance_id="room-news-worker",
        started_at=monotonic(),
        recovery_fence=None,
    )
    assert start.started and start.binding is None
    assert selected_room_news(actual.tools_config) == (resource.id, credential.id)
    async with TestSession() as read:
        run = await read.get_one(ConversationRun, room.run_id)
        assert run.status == "running" and run_news_selection(run) == (resource.id, credential.id)
