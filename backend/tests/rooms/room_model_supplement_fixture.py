"""Create a signed v5 Room turn with an active worker generation for dispatch tests."""

from uuid import UUID

import pytest
from httpx import AsyncClient

from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.config import settings
from app.conversation_gate import room_model_supplements as delivery
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_text import read_room_text_policy
from app.feature_settings import CHAT_STEER, with_feature
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    GateMode,
)
from app.services.room_followup_runtime import register_followup_runtime
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.room_result_grade_fixture import assert_run_output_grade
from tests.rooms.test_room_message_commands import receipt, send
from tests.rooms.test_room_retry_versions import _start_first_run


async def start_supplement_room(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, mode: GateMode
) -> tuple[RoomExecutionContext, GatePolicy, RunFence]:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(delivery, "tenant_session", lambda room: TestSession())
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, scene.actor.tenant_id)
        config = ConversationGateConfig(web_mode=mode, prohibit_original=mode == "enforce")
        tenant.settings = {
            **with_feature(tenant.settings, CHAT_STEER, True),
            WEB_PUBLISHED_KEY: mode != "off",
            SETTINGS_KEY: config.model_dump(mode="json"),
        }
        await db.commit()
    rid = str(scene.room.id)
    initial = receipt(
        await send(
            client,
            rid,
            "room_post",
            text="Summarize the draft",
            recipientIds=[{"kind": "agent", "id": str(scene.agents[0].id)}],
        ),
        rid,
        "room_post",
    )
    run_id, _ = await _start_first_run(scene, UUID(initial["assignmentIds"][0]))
    async with TestSession() as db:
        room = await room_context_for_run(db, run_id, actor=scene.actor, authz=scene.authz)
        await assert_run_output_grade(db, run_id, at_claim=True, current=True)
        policy = await read_room_text_policy(db, room.tenant_id)
        run = await db.get_one(ConversationRun, run_id)
        fence = claim_run_owner(run, "supplement-worker")
        await db.commit()
        with run_fence_scope(fence):
            await register_followup_runtime(db, room, run_id)
            await db.commit()

    return room, policy, fence
