"""Show a requester's registered search only while its native approval remains actionable."""

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import CurrentUser, get_current_user, get_org_context
from app.models.approval_request import ApprovalRequest
from app.models.authz import ResourceGrant
from app.models.credential import Credential
from app.models.room_journal import RoomEvent
from app.models.tool import Tool
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_timeline_assignments import project_current_wait, project_item
from app.services.room_timeline_scope import timeline_scope
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_held_connection import (  # noqa: PLC2701
    NEWS_CALL_ID,
    NEWS_QUERY,
    _start_news_run,
)
from tests.rooms.test_room_native_connection_support import CLIENT_ID, CLIENT_SECRET, NEWS
from tests.rooms.test_room_retry_versions import scene

__all__ = ["scene"]


async def test_only_requester_sees_live_news_approval_without_search_or_connection_details(
    scene: DirectWork,
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paused = await _start_news_run(scene, client, test_app, monkeypatch, expire=False)
    actor, room, authz = paused.scene.actor, paused.scene.room, paused.scene.authz
    approval = (
        await db.scalars(
            select(ApprovalRequest).where(
                ApprovalRequest.run_id == paused.run_id, ApprovalRequest.status == "pending"
            )
        )
    ).one()
    assert approval.interrupt_id == paused.interrupt_id and NEWS_QUERY not in str(approval.actions)
    private_values = (
        NEWS_QUERY,
        CLIENT_ID,
        CLIENT_SECRET,
        NEWS_CALL_ID,
        paused.interrupt_id,
        str(paused.tool_id),
        str(paused.credential_id),
        str(paused.run_id),
        str(paused.conversation_id),
    )

    async def expect(label: str) -> None:
        response = await client.get("/api/approvals")
        assert response.status_code == 200, response.text
        [item] = response.json()["items"]
        assert item["id"] == str(approval.id) and item["conversation_id"] is None
        assert item["actions"] == [
            {
                "name": label,
                "args": None,
                "description": None,
                "allowed_decisions": ["approve", "reject"],
            }
        ]
        assert all(value not in response.text for value in private_values)

    await expect(NEWS)
    await project_room_statuses(db, actor, room.id)
    event = (
        await db.scalars(
            select(RoomEvent).where(
                RoomEvent.origin_id == approval.id,
                RoomEvent.kind == "approval.status",
                RoomEvent.status == "pending",
            )
        )
    ).one()
    summary = await timeline_scope(db, actor, room_id=room.id, authz=authz)
    marker = await project_item(db, actor, summary, event)
    assert marker and marker.can_decide and marker.approval is None and marker.answer is None
    detail = await timeline_scope(
        db, actor, room_id=room.id, assignment_id=paused.assignment_id, authz=authz
    )
    assert await project_current_wait(db, actor, detail, through=event.seq - 1) is None
    current = await project_current_wait(db, actor, detail, through=event.seq)
    assert current and current.approval
    assert current.approval.approval_id == approval.id
    assert current.approval.tool == NEWS and tuple(current.approval.decisions) == (
        "approve",
        "reject",
    )
    assert all(
        value not in marker.model_dump_json() + current.model_dump_json()
        for value in private_values
    )
    await db.commit()

    other = CurrentUser(OTHER_USER_ID, "peer@example.test", "Peer")
    reader = unit_context(other.id)
    db.add(
        ResourceGrant(
            tenant_id=room.tenant_id,
            org_id=room.org_id,
            resource_type="room",
            resource_id=room.id,
            relation="manager",
            principal_type="user",
            principal_id=other.id,
        )
    )
    await seed_confirmed_membership(db, other.id, room)
    reader_authz = direct_work_authz(
        room, scene.agents, extra=[(f"user:{other.id}", "can_view", f"room:{room.id}")]
    )
    peer_scope = await timeline_scope(db, reader, room_id=room.id, authz=reader_authz)
    assert await project_item(db, reader, peer_scope, event) is None
    await db.commit()
    with monkeypatch.context() as peer:
        peer.setitem(test_app.dependency_overrides, get_current_user, lambda: other)
        peer.setitem(test_app.dependency_overrides, get_org_context, lambda: reader)
        response = await client.get("/api/approvals")
        assert response.status_code == 200 and response.json()["items"] == []
        count = await client.get("/api/approvals/pending-count")
        assert count.status_code == 200 and count.json() == {"count": 0}
    digest = approval.args_digest
    approval.args_digest = "0" * len(digest)
    await db.commit()
    await expect("<redacted>")
    approval.args_digest = digest
    credential = await db.get_one(Credential, paused.credential_id)
    credential.status = "expired"
    await db.commit()
    await expect("<redacted>")
    credential.status = "active"
    await db.commit()
    await expect(NEWS)
    tool = await db.get_one(Tool, paused.tool_id)
    tool.enabled = False
    await db.commit()
    await expect("<redacted>")
