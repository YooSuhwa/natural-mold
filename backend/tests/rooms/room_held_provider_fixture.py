"""Exercise the provider boundary of the physical child issued by the answered Room wait."""

from uuid import UUID

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select

from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.runtime_agent_builder import build_agent
from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.config import settings
from app.conversation_gate import room_model_supplements
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.room_text import read_room_text_policy
from app.dependencies import CurrentUser
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.room_supplement import RoomSupplement
from app.services.conversation_agent_context import resolve_agent_context
from tests.conftest import TestSession
from tests.test_conversation_gate_model import _RecordingModel


async def enable_held_test_model(model_id: UUID, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    monkeypatch.setattr("app.database.async_session", TestSession)
    async with TestSession() as db:
        model = await db.get_one(Model, model_id)
        model.provider = "e2e_scripted"
        await db.commit()


async def assert_held_model_delivery(room: RoomExecutionContext, supplement_id: UUID) -> None:
    assert room.run_id is not None
    async with TestSession() as db:
        child = await db.get_one(ConversationRun, room.run_id)
        assert child.parent_run_id is not None and child.source == "resume"
        fence = claim_run_owner(child, "room-question-resume-worker")
        await db.commit()
        policy = await read_room_text_policy(db, room.tenant_id)
        cfg = await resolve_agent_context(
            db,
            room.conversation_id,
            CurrentUser(room.user_id, "fixture@example.invalid", "Fixture"),
            context=room,
            room_text_policy=policy,
        )
        guard = RoomCallGuard.for_config(cfg)
        assert guard is not None and cfg.model_id is not None
    scripted = _RecordingModel(
        responses=[AIMessage(content="Friday with the appendix", id="checked-held-answer")]
    )
    provider = guard.model(scripted, UUID(cfg.model_id))
    with run_fence_scope(fence), chat_model_build(policy, room=room):
        graph = build_agent(provider, [], "Answer the requester")
        answer = await graph.ainvoke(
            {"messages": [{"role": "user", "content": "Friday", "id": "checked-answer-input"}]},
            {
                "configurable": {
                    "thread_id": str(room.conversation_id),
                    "moldy_run_id": str(room.run_id),
                }
            },
        )
    assert [m.content for m in scripted.seen[0] if m.type == "human"] == [
        "Friday",
        "Include the appendix in your next response.",
    ]
    assert len(scripted.seen) == 1
    assert [m.content for m in answer["messages"]] == ["Friday", "Friday with the appendix"]
    async with TestSession() as db:
        only = (await db.scalars(select(RoomSupplement))).one()
        assert only.id == supplement_id and only.dispatched_model_call_id is not None
        assert only.dispatched_run_id == room.run_id == only.delivery_run_id
        assert only.dispatched_run_id != only.source_run_id
        assert only.confirmed_reply_digest == room_model_supplements.supplement_reply_digest(
            room.run_id, only.dispatched_model_call_id, "checked-held-answer"
        )
