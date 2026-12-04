"""A supplement selected for a provider must still belong to its live requester and worker."""

from dataclasses import replace
from typing import Literal
from uuid import uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import select

from app.agent_runtime.lease_bound_model import LeaseSendGuard
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.prepared_run_registry import PreparedRunRegistry
from app.agent_runtime.prepared_run_support import provider_descriptor_id
from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.room_credentials import room_actor_policy
from app.agent_runtime.runtime_config import AgentConfig, PreparedRunBinding
from app.agent_runtime.runtime_effective_capabilities import ProviderOrigin
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.membership_sync import capture_user
from app.authz.outbox import process_outbox
from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.fence import RunFence, RunOwnershipLost, claim_run_owner, run_fence_scope
from app.config import settings
from app.conversation_gate import room_model_supplements as delivery
from app.conversation_gate.decisions import GateReason
from app.conversation_gate.policy import GatePolicy
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.organization import OrganizationMember
from app.models.room import RoomMemberPeriod
from app.models.room_supplement import RoomSupplement
from app.services.conversation_agent_context import resolve_agent_context
from tests.authz import prepared_run_testkit as lease_kit
from tests.authz.d04_support import allow
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import Projection
from tests.rooms.room_model_supplement_fixture import start_supplement_room
from tests.rooms.test_room_retry_versions import _send, scene
from tests.rooms.test_room_runtime_dispatch_guard import _ScriptedProvider

__all__ = ["scene"]


async def start_pending_supplement(
    scene: DirectWork,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[RoomExecutionContext, GatePolicy, RunFence, AgentConfig]:
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    monkeypatch.setattr("app.database.async_session", TestSession)
    agent = scene.agents[0]
    async with TestSession() as db:
        model = await db.get_one(Model, agent.model_id)
        model.provider = "e2e_scripted"
        await db.commit()

    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "enforce")
    accepted = await _send(
        client,
        scene,
        "room_followup",
        uuid4(),
        assignmentId=str(room.assignment_id),
        text="Include the second estimate.",
    )
    assert accepted.get("assignmentId") == str(room.assignment_id), accepted
    await bind_request_authz(
        direct_work_authz(
            scene.room, scene.agents, extra=allow(("can_use", f"llm_model:{agent.model_id}"))
        )
    )
    async with TestSession() as db:
        cfg = await resolve_agent_context(
            db,
            room.conversation_id,
            CurrentUser(room.user_id, "fixture@example.invalid", "Requester"),
            context=room,
            room_text_policy=policy,
        )
    return room, policy, fence, cfg


@pytest.mark.parametrize("change", ["requester_rejoined", "worker_replaced"])
async def test_selected_supplement_cannot_send_after_authority_changes(
    scene: DirectWork,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    change: Literal["requester_rejoined", "worker_replaced"],
) -> None:
    room, policy, fence, cfg = await start_pending_supplement(scene, client, monkeypatch)
    guard = RoomCallGuard.for_config(cfg)
    assert guard is not None
    calls: list[str] = []

    def respond() -> AIMessage:
        calls.append("sent")
        return AIMessage(content="Checked.")

    provider = guard.model(_ScriptedProvider(responses=[], reply=respond), scene.agents[0].model_id)
    with run_fence_scope(fence):
        assert (await provider.ainvoke("Before the instruction")).content == "Checked."
        async with delivery.room_supplements(
            room, policy, answered=frozenset(), call_id=uuid4()
        ) as docs:
            assert [d.content for d in docs] == ["Include the second estimate."]
            if change == "requester_rejoined":
                for status in ("suspended", "active"):
                    async with TestSession() as db:
                        member = await db.get_one(OrganizationMember, (room.org_id, room.user_id))
                        mutation = await capture_user(db, room.tenant_id, room.user_id, room.org_id)
                        member.status = status
                        await mutation.queue(db)
                        await db.commit()
                projection = Projection(visible={f"user:{room.user_id}"})
                drained = await process_outbox(TestSession, projection, authz=scene.authz)
                assert not drained.failed and not drained.deferred
                async with TestSession() as db:
                    current_period = await db.scalar(
                        select(RoomMemberPeriod.id).where(
                            RoomMemberPeriod.room_id == room.room_id,
                            RoomMemberPeriod.user_id == room.user_id,
                            RoomMemberPeriod.ended_at.is_(None),
                        )
                    )
                    assert current_period is not None and current_period != room.member_period_id
                with pytest.raises(AppError) as denied:
                    await provider.ainvoke(list(docs))
                assert denied.value.code == "ROOM_NOT_FOUND"
            else:
                async with TestSession() as db:
                    run = await db.get_one(ConversationRun, fence.run_id)
                    new_fence = claim_run_owner(run, "replacement-supplement-worker")
                    assert new_fence.generation > fence.generation
                    await db.commit()
                with pytest.raises(RunOwnershipLost):
                    await provider.ainvoke(list(docs))
    assert calls == ["sent"]
    async with TestSession() as db:
        item = (
            await db.scalars(
                select(RoomSupplement).where(RoomSupplement.assignment_id == room.assignment_id)
            )
        ).one()
        assert item.dispatched_run_id is item.dispatched_model_call_id is item.dispatched_at is None
        assert item.confirmed_reply_digest is None


async def test_prepared_provider_commits_pending_supplement_before_single_send(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    room, policy, fence, cfg = await start_pending_supplement(scene, client, monkeypatch)
    binding = PreparedRunBinding(
        room.tenant_id,
        room.org_id,
        room.user_id,
        room.agent_id,
        room.conversation_id,
        fence.run_id,
        cfg.thread_id,
        ("root",),
        room_context=room,
    )
    descriptor = provider_descriptor_id(
        "root", ProviderOrigin("primary", cfg.provider, cfg.model_name)
    )
    registry = PreparedRunRegistry()
    monkeypatch.setattr("app.agent_runtime.prepared_run_registry._registry", registry)
    token = registry.reserve(binding)
    lease = replace(
        lease_kit.lease(binding, token),
        descriptor_ids=frozenset({descriptor}),
        room_actor_policies={"root": room_actor_policy(cfg)},
    )
    await registry.stage(lease)
    registry.activate(binding.run_id, token=token, digest=lease.digest)
    guard = LeaseSendGuard(lease, descriptor, lease.descriptor_ids, TestSession)
    call_id = uuid4()
    entry = select(RoomSupplement).where(RoomSupplement.assignment_id == room.assignment_id)
    sent: list[str] = []

    def respond() -> AIMessage:
        sent.append("Revised estimate.")
        return AIMessage(content=sent[-1])

    provider = _ScriptedProvider(responses=[], reply=respond)
    try:
        with run_fence_scope(fence):
            async with delivery.room_supplements(
                room, policy, answered=frozenset(), call_id=call_id
            ) as messages:
                assert [m.content for m in messages] == ["Include the second estimate."]

                async def send_once() -> AIMessage:
                    async with TestSession() as observer:
                        item = (await observer.scalars(entry)).one()
                        assert item.dispatched_run_id == fence.run_id
                        assert item.dispatched_model_call_id == call_id
                        assert item.dispatched_at and item.confirmed_reply_digest is None
                    return await provider.ainvoke(list(messages))

                reply = await guard.send(send_once)
                assert reply.id is not None and reply.content == "Revised estimate."
                with pytest.raises(DispatchDeniedError) as denied:
                    await guard.send(send_once)
                assert denied.value.code == GateReason.INVALID_ADMISSION
                await delivery.confirm_supplement_reply(room, call_id=call_id, reply_id=reply.id)
    finally:
        await registry.terminalize(binding.run_id)
    assert sent == ["Revised estimate."]
    async with TestSession() as observer:
        item = (await observer.scalars(entry)).one()
        assert item.confirmed_reply_digest == delivery.supplement_reply_digest(
            fence.run_id, call_id, reply.id
        )
