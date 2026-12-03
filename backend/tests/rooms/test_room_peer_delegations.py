"""An agent can request peer work only from its own currently fenced room attempt."""

from dataclasses import replace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.approvals.tool_modes import AuditTarget, ToolApprovalPlan
from app.chat_recovery.fence import RunOwnershipLost, run_fence_scope
from app.conversation_gate.decisions import GateRejected
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment
from app.services.room_peer_delegations import admit_peer_question
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.room_model_supplement_fixture import start_supplement_room
from tests.rooms.test_room_retry_versions import scene as scene


async def test_duplicate_calls_reuse_the_sealed_receipt_and_require_the_current_owner(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "off")
    target = scene.agents[1].id
    plan = ToolApprovalPlan(
        "chat",
        audit=AuditTarget(
            room.tenant_id, room.org_id, room.user_id, str(room.agent_id), str(room.conversation_id)
        ),
    )
    question = "Check the previous month's source"
    with run_fence_scope(fence):
        async with TestSession() as db:
            row = await admit_peer_question(
                db,
                room,
                policy,
                plan,
                target_id=target,
                call_id="call_17",
                question=question,
                authz=scene.authz,
            )
            assert row.status == "accepted" and row.depth == 1
            assert (
                row.parent_assignment_id == room.assignment_id and row.parent_run_id == room.run_id
            )
            assert row.target_agent_id == target and question not in row.question_encrypted
            receipt_id = row.id
            await db.commit()
        async with TestSession() as db:
            row = await admit_peer_question(
                db,
                room,
                policy,
                plan,
                target_id=target,
                call_id="call_17",
                question=question,
                authz=scene.authz,
            )
            assert row.id == receipt_id
        async with TestSession() as db:
            with pytest.raises(GateRejected):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id="call_17",
                    question="different question",
                    authz=scene.authz,
                )
        async with TestSession() as db:
            with pytest.raises(GateRejected):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=room.agent_id,
                    call_id="call_18",
                    question=question,
                    authz=scene.authz,
                )
    with run_fence_scope(replace(fence, owner_token=uuid4())):
        async with TestSession() as db:
            with pytest.raises(RunOwnershipLost):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id="call_19",
                    question=question,
                    authz=scene.authz,
                )
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(RoomPeerDelegation)) == 1
        assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 1


async def test_current_company_policy_parks_before_any_child_and_blocks_a_disabled_target(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.resource_policy import ResourcePolicy

    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "off")
    target = scene.agents[1].id
    plan = ToolApprovalPlan(
        "chat",
        audit=AuditTarget(
            room.tenant_id, room.org_id, room.user_id, str(room.agent_id), str(room.conversation_id)
        ),
    )
    async with TestSession() as db:
        entry = ResourcePolicy(
            tenant_id=room.tenant_id,
            resource_key="builtin:task",
            default_mode="when",
            allowed_modes=["when"],
            rule={
                "all": [
                    {
                        "source": "args",
                        "path": "/description",
                        "op": "starts_with",
                        "value": "Publish",
                    }
                ]
            },
        )
        db.add(entry)
        await db.commit()
    with run_fence_scope(fence):
        for call_id, question, expected in [
            ("call_20", "Publish this report", "approval"),
            ("call_21", "Count the sources", "accepted"),
        ]:
            async with TestSession() as db:
                row = await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id=call_id,
                    question=question,
                    authz=scene.authz,
                )
                assert row.status == expected and row.child_assignment_id is None
                await db.commit()
        async with TestSession() as db:
            db.add(
                ResourcePolicy(
                    tenant_id=room.tenant_id, resource_key=f"agent:{target}", enabled=False
                )
            )
            await db.commit()
        async with TestSession() as db:
            with pytest.raises(GateRejected):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id="call_21",
                    question="Count the sources",
                    authz=scene.authz,
                )
            assert await db.scalar(select(func.count()).select_from(RoomPeerDelegation)) == 2
            assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 1


def test_named_legacy_company_ask_matches_the_agent_label_not_only_its_runtime_name() -> None:
    from app.guardrails.tool_risk import ToolRiskPolicy
    from app.models.agent import Agent
    from app.services.room_peer_delegations import peer_decision

    agent = Agent(id=uuid4(), name="조사 담당", runtime_name="researcher")
    plan = ToolApprovalPlan("chat", company=ToolRiskPolicy({}, frozenset({agent.name})))
    assert peer_decision(plan, agent, "check the source") == "ask"
