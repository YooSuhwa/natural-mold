"""Automatic tool approval records preserve the privacy of physical Room conversations."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.tool_modes import AUTO_ALLOWED, AuditTarget, AutoAllowedAuditMiddleware
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@pytest.mark.usefixtures("room_share_sessions")
async def test_auto_allowed_tool_activity_exposes_only_the_personal_thread(
    client: AsyncClient, db: AsyncSession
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
    await db.commit()

    async def tool_handler(request: SimpleNamespace) -> str:
        return request.tool_call["name"]

    for conversation in (personal, rows.conversation):
        target = AuditTarget(
            rows.actor.tenant_id,
            rows.actor.org_id,
            rows.actor.user_id,
            str(rows.agent.id),
            str(conversation.id),
        )
        middleware = AutoAllowedAuditMiddleware({"note": "agent_mode"}, target)
        request = SimpleNamespace(tool_call={"name": "note", "args": {}})
        assert await middleware.awrap_tool_call(request, tool_handler) == "note"

    records = (await db.scalars(select(AuditEvent).where(AuditEvent.action == AUTO_ALLOWED))).all()
    assert len(records) == 2
    assert {
        (record.target_type, record.event_metadata["thread_id"])
        for record in records
        if record.event_metadata
    } == {("agent", str(personal.id)), ("room_execution", str(rows.conversation.id))}

    page = await client.get(
        "/api/audit-events", params={"scope": "mine", "action": AUTO_ALLOWED, "limit": 1}
    )
    assert page.status_code == 200, page.text
    [item] = page.json()["items"]
    assert item["target_type"] == "agent" and item["target_id"] == str(rows.agent.id)
    assert item["metadata"]["thread_id"] == str(personal.id)
    assert page.json()["next_cursor"] is None
