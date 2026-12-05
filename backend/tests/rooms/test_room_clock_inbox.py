"""A pending requester's inbox can identify a checked clock without exposing its run."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.agent_runtime.room_clock_approval import bind_run_clock
from app.approvals import service
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.auth.jwt import create_access_token
from app.config import settings
from app.conversation_gate.room_text import read_room_text_policy
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, ROOM_CONTROL_VERSION
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.organization import Tenant
from app.models.room_journal import RoomEvent
from app.models.tool import AgentToolLink, Tool
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.room_active_assignments import active_assignments
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_authors import load_room_authors
from app.services.room_timeline_assignments import project_current_wait, project_item
from app.services.room_timeline_projection import project_room_event
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_items import work_items
from app.services.tenants.versioning import bump_timestamp
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_clock_checkpoint import _graph  # noqa: PLC2701
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_requester_clock_label_tracks_the_actual_pending_approval(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    await admit_room_execution_text(db, rows)
    policy = await read_room_text_policy(db, rows.actor.tenant_id)
    store = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: store)
    thread = str(rows.conversation.id)
    graph = _graph(
        store,
        policy,
        thread,
        AIMessage("", tool_calls=[{"name": "current_datetime", "args": {}, "id": "clock_call"}]),
        run_id=str(rows.run.id),
    )
    output = await graph.ainvoke(
        {"messages": [HumanMessage("What time is it?")]}, {"configurable": {"thread_id": thread}}
    )
    [slot] = output["__interrupt__"]
    approval = rows.approval
    assert approval is not None
    approval.interrupt_id = rows.run.interrupt_id = slot.id
    approval.args_digest = service.args_digest(slot.value)
    approval.actions = service.room_action_display(slot.value)
    rows.input.admission_policy_snapshot = policy.to_snapshot()
    rows.input.admission_policy_version = policy.version
    rows.input.admission_inspection_status = "not_required"
    rows.run.metadata_json = {
        ADMISSION_METADATA_KEY: policy.to_snapshot(),
        ROOM_CONTROL_METADATA_KEY: ROOM_CONTROL_VERSION,
        "room_interrupts": {slot.id: True},
    }
    clock = Tool(
        name="Private registration label", is_system=True, definition_key="builtin:current_datetime"
    )
    db.add(clock)
    await db.flush()
    bind_run_clock(rows.run, clock.id)
    link = AgentToolLink(agent_id=rows.agent.id, tool_id=clock.id, delegated_by=rows.agent.user_id)
    db.add(link)
    rows.agent.middleware_configs = [
        {"type": "human_in_the_loop", "params": {"interrupt_on": {"current_datetime": True}}}
    ]
    await db.commit()

    async def expect(label: str, *, status: str = "pending") -> None:
        response = await client.get("/api/approvals", params={"status": status})
        assert response.status_code == 200, response.text
        [item] = response.json()["items"]
        assert item["actions"] == [
            {
                "name": label,
                "args": None,
                "description": None,
                "allowed_decisions": ["approve", "reject"],
            }
        ]
        assert item["conversation_id"] is None
        for private in (thread, str(rows.run.id), str(clock.id), clock.name, slot.id):
            assert private not in response.text

    await expect("current_datetime")
    peer = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, peer)
    authz = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[(f"user:{peer.user_id}", "can_view", f"room:{rows.room.id}")],
    )
    await project_room_statuses(db, rows.actor, rows.room.id)
    await db.commit()
    event = (
        await db.scalars(
            select(RoomEvent).where(
                RoomEvent.kind == "approval.status",
                RoomEvent.status == "pending",
                RoomEvent.origin_id == approval.id,
            )
        )
    ).one()
    summary = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=authz)
    detail = await timeline_scope(
        db, rows.actor, room_id=rows.room.id, assignment_id=rows.assignment.id, authz=authz
    )
    peer_summary = await timeline_scope(db, peer, room_id=rows.room.id, authz=authz)
    with monkeypatch.context() as checked:
        # Room admission already supplied the authorized roster. Native approval and
        # assignment proofs must not reload the full directory for each decision.
        roster_reads = AsyncMock(wraps=load_room_authors)
        checked.setattr("app.services.room_timeline_scope.load_room_authors", roster_reads)
        decisions = await work_items(db, rows.actor, summary, "decisions", 0, 6, kind="approval")
        roster_reads.assert_not_awaited()
    assert decisions.total == 1
    assert [(item.target_id, item.assignment_id) for item in decisions.items] == [
        (approval.id, rows.assignment.id)
    ]
    with monkeypatch.context() as checked:
        checked.setattr(database, "async_session", TestSession)
        token = create_access_token(rows.actor.user_id)
        response = await client.get(
            f"/api/rooms/{rows.room.id}/work-items",
            params={"group": "decisions", "kind": "approval"},
            headers={
                "Cookie": f"{settings.cookie_name_access}={token}; "
                f"{ACTIVE_ORG_COOKIE}={rows.actor.org_id}"
            },
        )
    assert response.status_code == 200, response.text
    assert response.json() == decisions.model_dump(mode="json", by_alias=True)
    assert decisions.items[0].detail_allowed
    other_decisions = await work_items(db, peer, peer_summary, "decisions", 0, 6, kind="approval")
    assert other_decisions.total == 0 and other_decisions.items == []
    revoked = await timeline_scope(
        db, rows.actor, room_id=rows.room.id, authz=direct_work_authz(rows.room, [])
    )
    lost = await work_items(db, rows.actor, revoked, "decisions", 0, 6, kind="approval")
    assert lost.total == 0 and lost.items == []
    coarse = await project_item(db, rows.actor, summary, event)
    assert coarse and coarse.can_decide and coarse.answer is None and coarse.approval is None
    [plain] = (await active_assignments(db, rows.actor, summary)).items
    [owner_work] = (await active_assignments(db, rows.actor, summary, include_decisions=True)).items
    [peer_work] = (await active_assignments(db, peer, peer_summary, include_decisions=True)).items
    assert owner_work.assignment_id == rows.assignment.id and owner_work.can_decide is True
    assert "can_decide" not in plain.model_dump(exclude_none=True)
    assert "can_decide" not in peer_work.model_dump(exclude_none=True)
    for private in (str(approval.id), thread, str(rows.run.id), slot.id):
        assert private not in owner_work.model_dump_json()
    assert await project_room_event(db, peer, peer_summary, event) == []
    assert await project_current_wait(db, rows.actor, summary, through=event.seq) is None
    assert await project_current_wait(db, rows.actor, detail, through=event.seq - 1) is None
    actionable = await project_current_wait(db, rows.actor, detail, through=event.seq)
    assert actionable and actionable.approval and actionable.can_decide
    assert actionable.approval.model_dump(mode="json", by_alias=True) == {
        "approvalId": str(approval.id),
        "tool": "current_datetime",
        "decisions": ["approve", "reject"],
    }
    for private in (thread, str(rows.run.id), str(clock.id), clock.name, slot.id):
        assert (
            private not in coarse.model_dump_json() and private not in actionable.model_dump_json()
        )
    with monkeypatch.context() as paused:
        paused.setattr(settings, "conversation_gate_room_text_enabled", False)
        await expect("<redacted>")
    with monkeypatch.context() as unavailable:

        def offline() -> InMemorySaver:
            raise OSError("checkpoint unavailable")

        unavailable.setattr("app.agent_runtime.checkpointer.get_checkpointer", offline)
        await expect("<redacted>")
        hidden = await project_item(db, rows.actor, summary, event)
        assert hidden and hidden.can_decide is None and hidden.approval is None
        [unverified] = (
            await active_assignments(db, rows.actor, summary, include_decisions=True)
        ).items
        assert unverified.detail_allowed and unverified.can_decide is None
        assert await project_current_wait(db, rows.actor, detail, through=event.seq) is None
        unverified_decisions = await work_items(
            db, rows.actor, summary, "decisions", 0, 6, kind="approval"
        )
        assert unverified_decisions.total == 0 and unverified_decisions.items == []
    tenant = await db.get_one(Tenant, rows.actor.tenant_id)
    prior = dict(tenant.settings or {})
    tenant.settings = {
        **prior,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    await expect("<redacted>")
    tenant.settings = prior
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    await expect("current_datetime")
    link.link_status = "broken"
    await db.commit()
    await expect("<redacted>")
    link.link_status = "active"
    rows.assignment.wait_reason, rows.assignment.hold_reason = "held", "approval"
    await db.commit()
    await expect("<redacted>")
    rows.assignment.wait_reason, rows.assignment.hold_reason = "approval", None
    approval.expires_at = service.now() - timedelta(seconds=1)
    await db.commit()
    await expect("<redacted>")
    expired_pending = await work_items(db, rows.actor, summary, "decisions", 0, 6, kind="approval")
    assert expired_pending.total == 0 and expired_pending.items == []
    approval.status = "expired"
    await db.commit()
    await expect("<redacted>", status="done")
    finished = await work_items(db, rows.actor, summary, "decisions", 0, 6, kind="approval")
    assert finished.total == 0 and finished.items == []
