"""A shared fixed agent uses its owner's credentials and the room requester's approval."""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import inbox, recording, room_waits, service
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_actor import load_room_work_actor
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.dependencies import CurrentUser, get_current_user
from app.models.authz import ResourceGrant
from app.models.conversation import ROOM_SOURCE
from app.models.notification import Notification
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_execution_fixture import (
    APPROVAL_PAYLOAD,
    ExecutionRows,
    seed_unit_room_execution,
)
from tests.rooms.test_room_wait_recording import _interrupt


async def _shared_fixed_agent_work(db: AsyncSession) -> ExecutionRows:
    rows = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID, identity_mode="fixed")
    actor = rows.actor
    owner = OTHER_USER_ID
    assert actor.user_id != owner
    db.add(
        ResourceGrant(
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            resource_type="agent",
            resource_id=rows.agent.id,
            relation="consumer",
            principal_type="user",
            principal_id=actor.user_id,
        )
    )
    db.add(
        ResourceGrant(
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            resource_type="room",
            resource_id=rows.room.id,
            relation="member",
            principal_type="user",
            principal_id=owner,
        )
    )
    await seed_confirmed_membership(db, owner, rows.room)
    await db.commit()
    rights = {
        (f"user:{person}", permission, resource)
        for person in (owner, actor.user_id)
        for permission, resource in (
            ("can_view", f"room:{rows.room.id}"),
            ("can_request", f"room:{rows.room.id}"),
            ("can_run", f"agent:{rows.agent.id}"),
        )
    }
    authz = await bind_request_authz(AuthzService(FakeAuthz(frozenset(rights)), mode="enforce"))
    owner_state = await load_room_work_actor(
        db, unit_context(owner), rows.room.id, rows.agent.id, authz
    )
    assert owner_state.actor.user_id == owner
    proof = await room_context_for_run(db, rows.run.id, actor=actor)
    assert (proof.user_id, proof.credential_subject_user_id, proof.agent_owner_user_id) == (
        actor.user_id,
        owner,
        owner,
    )
    assert (rows.run.user_id, rows.run.on_behalf_of_user_id, rows.run.run_source) == (
        actor.user_id,
        owner,
        "CHAT",
    )
    return rows


@pytest.mark.parametrize("channel", ["inbox", "expiry"])
async def test_fixed_agent_approval_belongs_to_requester_through_decision_and_expiry(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
) -> None:
    rows = await _shared_fixed_agent_work(db)
    actor = rows.actor
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    interrupt_id = await _interrupt(db, rows, saver, APPROVAL_PAYLOAD)
    rows.assignment.status, rows.assignment.wait_reason = "waiting", "approval"
    await db.commit()
    [approval] = await recording.record_interrupted_run(rows.run.id, actor)
    assert (approval.source, approval.room_assignment_id, approval.run_id) == (
        ROOM_SOURCE,
        rows.assignment.id,
        rows.run.id,
    )
    assert (approval.requester_user_id, approval.subject_user_id, approval.decider_user_id) == (
        actor.user_id,
        actor.user_id,
        actor.user_id,
    )
    expected_link = f"/projects/{rows.room.id}?assignment={rows.assignment.id}"
    [notice] = list(
        await db.scalars(select(Notification).where(Notification.target_id == approval.id))
    )
    assert (notice.kind, notice.user_id, notice.link) == (
        "approval.requested",
        actor.user_id,
        expected_link,
    )
    url = f"/api/approvals/{approval.id}/decision"
    body = {"decisions": [{"type": "reject"}]}

    async def credential_owner() -> CurrentUser:
        return CurrentUser(
            id=OTHER_USER_ID, email="other@test.com", name="Other", is_super_user=False
        )

    with monkeypatch.context() as as_owner:
        as_owner.setitem(test_app.dependency_overrides, get_current_user, credential_owner)
        assert (await client.get("/api/approvals/pending-count")).json() == {"count": 0}
        assert (await client.get("/api/approvals")).json()["items"] == []
        assert (await client.post(url, json=body)).status_code == 404

    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 1}
    [visible] = (await client.get("/api/approvals")).json()["items"]
    assert (visible["id"], visible["assignment_id"], visible["conversation_id"]) == (
        str(approval.id),
        str(rows.assignment.id),
        None,
    )
    if channel == "inbox":
        response = await client.post(url, json=body)
        assert response.status_code == 200, response.text
        expected_status, expected_decider = "rejected", actor.user_id
    else:
        attached = await db.merge(approval)
        attached.expires_at = service.now() - timedelta(seconds=1)
        await db.commit()
        assert await inbox.expire_due() == 1
        await db.refresh(attached)
        [expired_notice] = list(
            await db.scalars(
                select(Notification).where(
                    Notification.target_id == approval.id, Notification.kind == "approval.decided"
                )
            )
        )
        assert (expired_notice.user_id, expired_notice.link) == (actor.user_id, expected_link)
        expected_status, expected_decider = "expired", None

    saved = await room_waits.load_room_resume(db, rows.assignment.id)
    assert saved is not None
    decided, params = saved
    assert (decided.id, decided.status, decided.decided_by, decided.channel) == (
        approval.id,
        expected_status,
        expected_decider,
        channel,
    )
    assert decided.resumed_run_id is None
    assert params.responses is not None
    [cell] = params.responses
    assert (cell.interrupt_id, cell.response) == (interrupt_id, body)
