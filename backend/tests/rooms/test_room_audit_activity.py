"""Personal activity retains safe approval receipts and excludes physical room execution."""

from datetime import UTC, datetime
from uuid import uuid4

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp import decisions
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.services import audit_service, conversation_run_service
from app.services.conversation_audit_service import record_conversation_run_audit
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import ME, OTHER, grant_company_role, grant_org_role
from tests.rooms.room_execution_fixture import seed_unit_room_execution


async def test_private_execution_events_do_not_use_or_displace_activity_page_slots(
    client: AsyncClient, db: AsyncSession
) -> None:
    rows = await seed_unit_room_execution(db)
    visible = await audit_service.record_event(
        db,
        action="room.archive",
        actor_type="user",
        actor_user_id=rows.actor.user_id,
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        target_type="room",
        target_id=rows.room.id,
        outcome="success",
    )
    await record_conversation_run_audit(db, action="conversation.run_stale", run=rows.run)
    # Other runtime emitters address an MCP/skill resource and carry only a physical run ID.
    tool = await audit_service.record_event(
        db,
        action="mcp.tool_call",
        actor_type="system",
        owner_user_id=rows.actor.user_id,
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        target_type="mcp_tool",
        target_id=uuid4(),
        run_id=rows.run.id,
        outcome="success",
    )
    await db.commit()
    # Tool decisions may lack a run ID; the server's execution context still names the thread.
    await decisions.record(
        decisions.DecisionContext.from_config(
            {
                "user_id": str(rows.actor.user_id),
                "tenant_id": str(rows.actor.tenant_id),
                "org_id": str(rows.actor.org_id),
                "conversation_id": str(rows.conversation.id),
                "mcp_tool_id": str(uuid4()),
            },
            risk_level="read",
            gateway=True,
        ),
        outcome="success",
        reason_code=None,
        arguments={},
        attempts=1,
        run_id=None,
    )
    tool_without_run = await db.scalar(
        select(AuditEvent).where(AuditEvent.action == decisions.ACTION, AuditEvent.run_id.is_(None))
    )
    assert tool_without_run is not None and tool_without_run.target_type == "room_execution"
    events = (
        await db.scalars(select(AuditEvent).where(AuditEvent.run_id == str(rows.run.id)))
    ).all()
    assert {event.action for event in events} == {"conversation.run_stale", tool.action}
    assert {event.target_type for event in events} == {"room_execution"}
    assert {event.event_metadata["resource_type"] for event in events if event.event_metadata} == {
        "conversation",
        "mcp_tool",
    }
    page = await client.get("/api/audit-events", params={"scope": "mine", "limit": 1})
    assert page.status_code == 200, page.text
    assert [item["id"] for item in page.json()["items"]] == [str(visible.id)]
    assert page.json()["next_cursor"] is None
    for query in (
        {"run_id": str(rows.run.id)},
        {"target_type": "room_execution"},
        {"action": tool.action},
    ):
        hidden = await client.get("/api/audit-events", params=query)
        assert hidden.status_code == 200 and hidden.json()["items"] == []


async def test_account_and_admin_feeds_keep_ordinary_run_evidence(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    rows = await seed_unit_room_execution(db)
    personal = Conversation(
        agent_id=rows.agent.id,
        agent_name_snapshot=rows.agent.name,
        user_id=rows.actor.user_id,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        last_activity_at=datetime.now(UTC),
    )
    db.add(personal)
    await db.flush()
    ordinary = await conversation_run_service.create_run(
        db,
        conversation_id=personal.id,
        agent_id=rows.agent.id,
        context=rows.actor,
        source="chat",
        input_preview=None,
    )
    action = "conversation.run_stale"
    for run in (ordinary, rows.run):
        await record_conversation_run_audit(db, action=action, run=run)
    await db.commit()
    await grant_org_role(db, OTHER.id, "admin")
    await grant_company_role(db, OTHER.id, "auditor")
    for user, path, scope in (
        (ME, "/api/audit-events", "mine"),
        (ME, "/api/audit-events", "all"),
        (OTHER, "/api/audit-events", "org"),
        (OTHER, f"/api/orgs/{rows.actor.org_id}/audit-events", None),
        (OTHER, f"/api/tenants/{rows.actor.tenant_id}/audit-events", None),
    ):
        with acting_as(test_app, user, rows.actor.org_id):
            query = {"action": action, **({"scope": scope} if scope else {})}
            page = await client.get(path, params=query)
            assert page.status_code == 200, page.text
            [item] = page.json()["items"]
            assert item["target_type"] == "conversation" and item["run_id"] == str(ordinary.id)
            assert item["target_id"] == str(personal.id)
            filtered = await client.get(path, params={**query, "run_id": str(rows.run.id)})
            assert filtered.status_code == 200 and filtered.json()["items"] == []
