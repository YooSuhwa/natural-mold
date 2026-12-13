"""A private schedule can only select and display conversations outside Rooms."""

from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.trigger_scope import require_trigger_actor
from app.config import settings
from app.exceptions import NotFoundError
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.services.trigger_conversation_runtime import resolve_schedule_conversation
from tests.login_fixture import fixture_csrf
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_ag_ui_v1_read_recovery import _sign_in


async def test_room_attempt_is_ineligible_as_a_selected_schedule_target(
    raw_client: AsyncClient, db: AsyncSession
) -> None:
    rows = await seed_unit_room_execution(db)
    await db.commit()
    await _sign_in(raw_client)
    csrf = fixture_csrf(rows.actor.user_id)
    raw_client.cookies.set(settings.cookie_name_csrf, csrf)
    raw_client.headers["X-CSRF-Token"] = csrf

    parent = f"/api/agents/{rows.agent.id}"
    ordinary = await raw_client.post(f"{parent}/conversations", json={"title": "Personal"})
    assert ordinary.status_code == 201, ordinary.text
    payload = {
        "name": "Private schedule",
        "trigger_type": "interval",
        "schedule_config": {"interval_minutes": 30},
        "input_message": "Fixture",
        "conversation_policy": "selected_conversation",
        "target_conversation_id": ordinary.json()["id"],
    }
    created = await raw_client.post(f"{parent}/triggers", json=payload)
    assert created.status_code == 201, created.text
    schedule = created.json()

    for target in (rows.conversation.id, uuid4()):
        selected = {"target_conversation_id": str(target)}
        for method, path, body in (
            ("POST", f"{parent}/triggers", {**payload, **selected}),
            ("PUT", f"{parent}/triggers/{schedule['id']}", selected),
            ("PATCH", f"/api/triggers/{schedule['id']}", selected),
        ):
            response = await raw_client.request(method, path, json=body)
            assert response.status_code == 404, (method, path, response.text)
            assert response.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"
    assert await db.scalar(select(func.count()).select_from(AgentTrigger)) == 1
    persisted = await db.get(AgentTrigger, UUID(schedule["id"]))
    assert persisted is not None and str(persisted.target_conversation_id) == ordinary.json()["id"]


async def test_room_bound_schedule_and_firings_do_not_appear_in_personal_history(
    raw_client: AsyncClient, db: AsyncSession
) -> None:
    rows = await seed_unit_room_execution(db)
    shared = {
        "org_id": rows.actor.org_id,
        "tenant_id": rows.actor.tenant_id,
        "user_id": rows.actor.user_id,
        "agent_id": rows.agent.id,
        "trigger_type": "interval",
        "schedule_config": {"interval_minutes": 30},
        "input_message": "Synthetic firing",
    }
    normal = AgentTrigger(**shared, name="Personal")
    stored = AgentTrigger(
        **shared, name="Invalid reference", schedule_conversation_id=rows.conversation.id
    )
    db.add_all((normal, stored))
    await db.flush()
    firing = {
        "trigger_id": normal.id,
        "agent_id": rows.agent.id,
        "tenant_id": rows.actor.tenant_id,
        "user_id": rows.actor.user_id,
        "trigger_name_snapshot": normal.name,
        "input_message": normal.input_message,
        "status": "success",
    }
    ordinary = AgentTriggerRun(**firing)
    db.add_all(
        (
            ordinary,
            AgentTriggerRun(**firing, conversation_id=rows.conversation.id),
            AgentTriggerRun(**firing, conversation_run_id=rows.run.id),
        )
    )
    await db.commit()
    await _sign_in(raw_client)
    for path in ("/api/triggers", f"/api/agents/{rows.agent.id}/triggers"):
        response = await raw_client.get(path)
        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()] == [str(normal.id)]
    summary = await raw_client.get("/api/triggers/summary")
    assert summary.json() == {"total_unread": 0, "active_count": 1}
    history = await raw_client.get(f"/api/triggers/{normal.id}/runs")
    assert history.status_code == 200, history.text
    assert [row["id"] for row in history.json()] == [str(ordinary.id)]
    assert (await raw_client.get(f"/api/triggers/{stored.id}/runs")).status_code == 404

    with pytest.raises(NotFoundError):
        await require_trigger_actor(db, stored)
    with pytest.raises(NotFoundError):
        await resolve_schedule_conversation(db, stored, rows.actor)
