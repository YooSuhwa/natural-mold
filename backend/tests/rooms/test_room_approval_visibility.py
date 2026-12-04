"""Only the current requester can review an assignment's interrupt from the inbox."""

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service
from app.approvals.room_visibility import authorized_room_approval_ids
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.approval_request import ApprovalRequest
from app.models.organization import Tenant
from tests.authz.e01_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.room_execution_fixture import next_room_attempt, seed_unit_room_execution


async def test_only_the_requester_sees_the_public_assignment_link(
    client: AsyncClient, db: AsyncSession
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    approval = rows.approval
    assert approval is not None
    approval.actions = [
        {
            "name": "review",
            "args": {str(rows.run.id): f"/conversations/{rows.conversation.id}/review.txt"},
            "allowed_decisions": ["approve", "reject"],
        }
    ]
    await db.commit()

    response = await client.get("/api/approvals")
    assert response.status_code == 200
    [item] = response.json()["items"]
    assert (item["id"], item["room_id"], item["assignment_id"]) == (
        str(approval.id),
        str(rows.room.id),
        str(rows.assignment.id),
    )
    assert item["source"] == "room" and item["conversation_id"] is None
    assert str(rows.run.id) not in response.text and str(rows.conversation.id) not in response.text
    assert item["actions"] == [
        {
            "name": "<redacted>",
            "args": None,
            "description": None,
            "allowed_decisions": ["approve", "reject"],
        }
    ]
    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 1}
    assert (await client.get("/api/approvals/runs?state=waiting")).json()["items"] == []
    assert (
        await client.get(f"/api/approvals?parent_conversation_id={rows.conversation.id}")
    ).json()["items"] == []
    assert (
        await service.list_for_decider(db, unit_context(OTHER_USER_ID), pending=True, limit=10)
        == []
    )
    assert await service.pending_count(db, unit_context(OTHER_USER_ID)) == 0

    tenant = await db.get(Tenant, rows.actor.tenant_id)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()
    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 1}


async def test_closed_approval_links_to_its_original_attempt_until_membership_ends(
    client: AsyncClient, db: AsyncSession
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    approval = rows.approval
    assert approval is not None
    approval.status = "approved"
    approval.decided_at = datetime.now(UTC)
    await next_room_attempt(db, rows)
    await db.commit()
    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 0}
    response = await client.get("/api/approvals?status=done")
    assert response.status_code == 200
    [item] = response.json()["items"]
    assert item["assignment_id"] == str(rows.assignment.id)
    assert item["id"] == str(approval.id) and item["conversation_id"] is None
    rows.period.ended_at = datetime.now(UTC)
    await db.commit()
    assert (await client.get("/api/approvals?status=done")).json()["items"] == []


@pytest.mark.parametrize("loss", ["period", "roster", "new_attempt", "agent", "wrong_interrupt"])
async def test_lost_or_superseded_authority_disappears_from_page_and_badge(
    db: AsyncSession, client: AsyncClient, loss: str
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    approval = rows.approval
    assert approval is not None
    await db.commit()
    assert await authorized_room_approval_ids(db, rows.actor, [approval.id]) == {approval.id}
    if loss == "period":
        rows.period.ended_at = datetime.now(UTC)
    elif loss == "roster":
        rows.roster.agent_id = None
    elif loss == "new_attempt":
        await next_room_attempt(db, rows)
    elif loss == "agent":
        rows.agent.archived_at = datetime.now(UTC)
    else:
        approval.interrupt_id = "another-interrupt"
    await db.commit()
    assert (await client.get("/api/approvals")).json()["items"] == []
    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 0}


async def test_two_checkpoint_interrupts_of_one_physical_run_are_both_visible(
    db: AsyncSession, client: AsyncClient
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    root = rows.approval
    assert root is not None
    child = ApprovalRequest(
        room_assignment_id=rows.assignment.id,
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        conversation_id=rows.conversation.id,
        run_id=rows.run.id,
        agent_id=rows.agent.id,
        source="room",
        subject_user_id=rows.actor.user_id,
        requester_user_id=rows.actor.user_id,
        decider_user_id=rows.actor.user_id,
        interrupt_id="child-approval",
        args_digest=root.args_digest,
        expires_at=root.expires_at,
        policy_version=root.policy_version,
        policy_hash=root.policy_hash,
    )
    rows.run.metadata_json = {
        **(rows.run.metadata_json or {}),
        "room_interrupts": {root.interrupt_id: True, child.interrupt_id: True},
    }
    db.add(child)
    await db.commit()
    page = (await client.get("/api/approvals")).json()["items"]
    assert {item["id"] for item in page} == {str(root.id), str(child.id)}
    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 2}
