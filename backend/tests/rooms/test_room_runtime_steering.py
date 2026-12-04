"""Captured chat features never reconnect a room assignment to private delivery."""

from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.chat_steer_middleware import root_steer_middleware
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_runs.sources import INBOX_DELIVERY
from app.feature_settings import CHAT_STEER
from app.models.conversation_run import FEATURE_SNAPSHOT, ConversationRun
from app.services.conversation_run_steers import CONVERSATION_STEERS
from app.services.run_feature_settings import configure_run_steering
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_executor import _cfg


@pytest.fixture
async def bound_chat(db: AsyncSession) -> tuple[AgentConfig, ConversationRun]:
    rows = await seed_unit_room_execution(db)
    context = await room_context_for_run(
        db, rows.run.id, actor=rows.actor, authz=AuthzService(FakeAuthz(), mode="legacy")
    )
    cfg = replace(_cfg(), org_context=context, thread_id=str(rows.conversation.id))
    return cfg, rows.run


@pytest.mark.parametrize("flags", [{CHAT_STEER: True}, {INBOX_DELIVERY: True}, {}])
async def test_rehydration_clears_private_delivery_even_with_a_legacy_snapshot(
    db: AsyncSession, bound_chat: tuple[AgentConfig, ConversationRun], flags: dict[str, bool]
) -> None:
    room, run = bound_chat
    await db.refresh(run, ["metadata_json"])
    metadata = dict(run.metadata_json or {})
    if flags:
        metadata[FEATURE_SNAPSHOT] = flags
    else:
        metadata.pop(FEATURE_SNAPSHOT, None)
    run.metadata_json = metadata
    await db.flush()
    await db.refresh(run, ["metadata_json"])
    # Legacy snapshots preserve the ordinary store they were given. A room
    # resume must clear even a store inherited from an earlier chat config.
    ordinary = _cfg(steer_store=None if flags else CONVERSATION_STEERS)
    room.steer_store = CONVERSATION_STEERS

    configure_run_steering(run, ordinary)
    configure_run_steering(run, room)

    assert ordinary.steer_store is CONVERSATION_STEERS
    assert room.steer_store is None


@pytest.mark.parametrize("prepared", [False, True], ids=["direct", "prepared"])
def test_compiler_refuses_private_delivery_store_on_a_room(
    bound_chat: tuple[AgentConfig, ConversationRun],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    prepared: bool,
) -> None:
    cfg, run = bound_chat
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    ordinary = _cfg(thread_id=cfg.thread_id, steer_store=CONVERSATION_STEERS)
    # Bypass the hydration guard deliberately to exercise the compiler itself.
    cfg.steer_store = CONVERSATION_STEERS
    output = tmp_path if prepared else None

    def modules(config: AgentConfig) -> int:
        return len(
            root_steer_middleware(
                config, run_id=str(run.id), is_trigger_mode=False, prepared_output_root=output
            )
        )

    assert modules(ordinary) == 1
    assert modules(cfg) == 0
