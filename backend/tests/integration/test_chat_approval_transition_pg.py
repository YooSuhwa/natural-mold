"""An immediate explicit approval cannot hold the locks needed to commit its own interrupt."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.agent_runtime import checkpointer
from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import stored_protocol_event
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.approvals import service as approvals
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.authz.org_context import OrgContext
from app.config import settings
from app.database import ShieldedAsyncSession, tenant_session
from app.dependencies import get_db
from app.main import create_app
from app.models import (
    Agent,
    Conversation,
    ConversationRun,
    Model,
    Organization,
    OrganizationMember,
    TenantMember,
    User,
)
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.routers import conversation_ag_ui_commands
from app.services import (
    ag_ui_deferred_delivery,
    audit_service,
    conversation_run_worker,
    trace_storage,
)
from app.services.conversation_run_transitions import _transition
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.legacy_chat_fixture import opt_out_of_chat_gate
from tests.login_fixture import fixture_access, fixture_csrf
from tests.test_ag_ui_pending_checkpoint import Answers, ask

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

APPROVAL_PAYLOAD = {
    "action_requests": [{"name": "execute_in_skill", "args": {"command": "make report"}}],
    "review_configs": [
        {"action_name": "execute_in_skill", "allowed_decisions": ["approve", "reject"]}
    ],
}


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


@dataclass(frozen=True)
class Turn:
    actor: OrgContext
    room: UUID
    run: UUID
    interrupt: str


def _seed(lab: RlsLab) -> Turn:
    tenant = lab.tenant_a
    with Session(lab.admin) as db:
        db.execute(opt_out_of_chat_gate(tenant))
        account = User(name="Owner", email=f"{uuid4().hex}@test.invalid")
        organization = Organization(tenant_id=tenant, name="Approval org", slug=uuid4().hex)
        model = Model(provider="openai", model_name="gpt-4o", display_name="Test")
        db.add_all([account, organization, model])
        db.flush()
        context = OrgContext(organization.id, tenant, account.id)
        scope = {"user_id": account.id, "org_id": organization.id, "tenant_id": tenant}
        assistant = Agent(**scope, name="Assistant", system_prompt="test", model_id=model.id)
        db.add_all(
            [
                assistant,
                TenantMember(tenant_id=tenant, user_id=account.id),
                OrganizationMember(**scope),
            ]
        )
        db.flush()
        room = Conversation(
            **scope,
            agent_id=assistant.id,
            agent_name_snapshot=assistant.name,
            last_activity_at=datetime.now(UTC),
        )
        db.add(room)
        db.flush()
        run = ConversationRun(
            **scope,
            conversation_id=room.id,
            agent_id=assistant.id,
            source="chat",
            status="running",
            is_active=True,
        )
        db.add(run)
        db.flush()
        turn = Turn(context, room.id, run.id, uuid4().hex)
        db.commit()
        return turn


async def _publish(turn: Turn, db: AsyncSession) -> None:
    async def persist(events: list[dict[str, Any]]) -> None:
        await trace_storage.append_events(
            db, conversation_id=turn.room, assistant_msg_id=str(turn.run), events_chunk=events
        )
        await db.commit()

    delivery = ProtocolEventDelivery(run_id=str(turn.run), persist_callback=persist)
    wire = await delivery.emit(
        stored_protocol_event(
            run_id=str(turn.run),
            thread_id=str(turn.room),
            seq=1,
            method="input.requested",
            namespace=[],
            data={
                "interrupt_id": turn.interrupt,
                "payload": APPROVAL_PAYLOAD,
            },
        )
    )
    assert "input.requested" in wire and turn.interrupt in wire
    await delivery.close()


def _revoke(lab: RlsLab, actor: OrgContext) -> None:
    with lab.admin.begin() as db:
        db.execute(sa.text("SET LOCAL lock_timeout = '30s'"))
        db.execute(
            sa.update(OrganizationMember)
            .where(
                OrganizationMember.org_id == actor.org_id,
                OrganizationMember.user_id == actor.user_id,
            )
            .values(status="removed")
        )


@pytest.mark.parametrize("case", ["single", "two-tabs", "revoked"])
async def test_public_approval_during_worker_interrupt_commit(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch, case: Literal["single", "two-tabs", "revoked"]
) -> None:
    turn = _seed(lab)
    engine = create_async_engine(async_url(lab.app_url))
    sessions = async_sessionmaker(engine, class_=ShieldedAsyncSession, expire_on_commit=False)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(conversation_run_worker, "async_session", sessions)
    monkeypatch.setattr(audit_service, "async_session", sessions)
    saver = InMemorySaver()
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: saver)
    builder = StateGraph(Answers)
    builder.add_node("review", ask(APPROVAL_PAYLOAD)).add_edge(START, "review").add_edge(
        "review", END
    )
    graph = builder.compile(checkpointer=saver)
    config = run_configurable(str(turn.room), turn.run, turn.actor.tenant_id)
    paused = await graph.ainvoke({"answers": []}, {"configurable": config})
    (slot,) = paused["__interrupt__"]
    turn = replace(turn, interrupt=slot.id)
    app = create_app()
    wake = AsyncMock()
    monkeypatch.setattr(ag_ui_deferred_delivery, "dispatch_ag_ui_run", wake)
    monkeypatch.setattr(
        conversation_ag_ui_commands,
        "ag_ui_run_response",
        AsyncMock(side_effect=lambda *args: StreamingResponse(iter(()))),
    )

    async def database() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = database
    try:
        async with tenant_session(turn.actor, maker=sessions) as writer:
            await _publish(turn, writer)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            owner = turn.actor.user_id
            csrf = fixture_csrf(owner)
            client.cookies.set(
                settings.cookie_name_access, await fixture_access(owner, sessions=sessions)
            )
            client.cookies.set(settings.cookie_name_csrf, csrf)
            client.cookies.set(ACTIVE_ORG_COOKIE, str(turn.actor.org_id))
            client.headers["X-CSRF-Token"] = csrf
            url = f"/api/conversations/{turn.room}/ag-ui/runs"

            async def approve(public_id: str) -> httpx.Response:
                return await client.post(
                    url,
                    json={
                        "threadId": str(turn.room),
                        "runId": public_id,
                        "messages": [],
                        "resume": [
                            {
                                "interruptId": turn.interrupt,
                                "status": "resolved",
                                "payload": {"decisions": [{"type": "approve"}]},
                            }
                        ],
                    },
                )

            early = await asyncio.wait_for(approve("first-tab"), 12)
            assert (early.status_code, early.json()["error"]["code"]) == (409, "STALE_INTERRUPT")
            wake.assert_not_awaited()
            async with tenant_session(turn.actor, maker=sessions) as writer:
                parent = await writer.get(
                    ConversationRun, turn.run, with_for_update={"nowait": True}
                )
                assert parent is not None and parent.status == "running"
                assert (
                    await writer.scalar(
                        sa.select(sa.func.count())
                        .select_from(AgUiCommandReceipt)
                        .where(AgUiCommandReceipt.conversation_id == turn.room)
                    )
                    == 0
                )
                await approvals.record_pending(
                    writer,
                    parent,
                    [approvals.PendingInterrupt(slot.id, APPROVAL_PAYLOAD)],
                    origin=approvals.RunOrigin(),
                )
                await writer.commit()
            _, status = await asyncio.wait_for(
                _transition(
                    turn.run,
                    "interrupted",
                    tenant=turn.actor,
                    interrupt_id=turn.interrupt,
                    model_name="test",
                    run_metrics=RunMetricsAccumulator(started_at=None),
                    terminal_event_for_status=lambda terminal: dict(
                        stored_protocol_event(
                            run_id=str(turn.run),
                            thread_id=str(turn.room),
                            seq=2,
                            method="lifecycle",
                            namespace=[],
                            data={"event": terminal},
                        )
                    ),
                ),
                12,
            )
            assert status == "interrupted"
            if case == "revoked":
                await asyncio.to_thread(_revoke, lab, turn.actor)
            submissions = [approve("first-tab")]
            if case == "two-tabs":
                submissions.append(approve("second-tab"))
            replies = await asyncio.wait_for(asyncio.gather(*submissions), 12)
            with lab.admin.connect() as admin:
                children = list(
                    admin.scalars(
                        sa.select(ConversationRun.id).where(
                            ConversationRun.parent_run_id == turn.run
                        )
                    )
                )
                receipts = list(
                    admin.scalars(
                        sa.select(AgUiCommandReceipt.run_id).where(
                            AgUiCommandReceipt.conversation_id == turn.room
                        )
                    )
                )
            if case == "revoked":
                assert replies[0].status_code in (403, 404)
                assert children == receipts == []
                wake.assert_not_awaited()
            else:
                statuses = sorted(reply.status_code for reply in replies)
                assert statuses == ([200, 409] if case == "two-tabs" else [200]), [
                    reply.text for reply in replies
                ]
                assert len(children) == 1 and children == receipts
                wake.assert_awaited_once_with(children[0])
    finally:
        await engine.dispose()
