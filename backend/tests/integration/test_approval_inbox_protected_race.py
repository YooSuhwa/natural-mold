"""The inbox and the chat card decide one protected request at the same moment."""

import asyncio
import os
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.agent_runtime import checkpointer
from app.agent_runtime.langgraph_pending_inputs import pending_input_requested_events
from app.agent_runtime.protocol_persistence import persistable_protocol_event
from app.approvals import service as approvals
from app.conversation_gate.policy import current_web_ingress_policy
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.routers import conversation_ag_ui_commands
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import ag_ui_deferred_delivery, conversation_run_service, trace_storage
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_chat_steer_concurrency import ActiveChat, active_chat
from tests.test_ag_ui_pending_checkpoint import Answers, StateGraph, ask

__all__ = ["active_chat"]

_BLOCKED = text("""
    WITH RECURSIVE blocked(pid) AS (
        SELECT pg_backend_pid()
        UNION
        SELECT activity.pid FROM pg_stat_activity activity, blocked
        WHERE activity.datname = current_database()
          AND blocked.pid = ANY(pg_blocking_pids(activity.pid))
    )
    SELECT count(*) - 1 FROM blocked
""")


@pytest.fixture
async def protected_chat(active_chat: ActiveChat) -> AsyncIterator[ActiveChat]:
    """The company is shared with the other tests on this database: put its settings back."""
    tenant_id = unit_context(active_chat.user_id).tenant_id
    async with active_chat.sessions.begin() as db:
        tenant = await db.get_one(Tenant, tenant_id)
        saved = dict(tenant.settings or {})
        tenant.settings = {
            **saved,
            SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
            WEB_PUBLISHED_KEY: True,
        }
    try:
        yield active_chat
    finally:
        async with active_chat.sessions.begin() as db:
            (await db.get_one(Tenant, tenant_id)).settings = saved


async def test_one_of_two_simultaneous_decisions_resumes_the_protected_run(
    protected_chat: ActiveChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = protected_chat
    scope = unit_context(chat.user_id)
    payload = {
        "action_requests": [{"name": "review_note", "args": {"text": "A note"}}],
        "review_configs": [
            {"action_name": "review_note", "allowed_decisions": ["approve", "reject"]}
        ],
    }
    wake = AsyncMock()
    monkeypatch.setattr(ag_ui_deferred_delivery, "dispatch_ag_ui_run", wake)
    monkeypatch.setattr(
        conversation_ag_ui_commands,
        "ag_ui_run_response",
        AsyncMock(
            side_effect=lambda *args: StreamingResponse(iter(()), media_type="text/event-stream")
        ),
    )
    dsn = make_url(os.environ["INTEGRATION_DATABASE_URL"]).set(drivername="postgresql")
    async with AsyncPostgresSaver.from_conn_string(
        dsn.render_as_string(hide_password=False)
    ) as saver:
        await saver.setup()
        monkeypatch.setattr(checkpointer, "_checkpointer", saver)
        builder = StateGraph(Answers)
        builder.add_node("review", ask(payload)).set_entry_point("review")
        graph = builder.compile(checkpointer=saver)
        config = run_configurable(str(chat.conversation_id), chat.run_id, scope.tenant_id)
        paused = await graph.ainvoke({"answers": []}, {"configurable": config}, durability="sync")
        (slot,) = paused["__interrupt__"]
        (event,) = await pending_input_requested_events(
            graph,
            {"configurable": config},
            run_id=str(chat.run_id),
            thread_id=str(chat.conversation_id),
            emitted=[],
        )
        async with chat.sessions.begin() as db:
            await trace_storage.append_events(
                db,
                conversation_id=chat.conversation_id,
                assistant_msg_id=str(chat.run_id),
                events_chunk=[persistable_protocol_event(event)],
            )
        async with chat.sessions() as db:
            policy = await current_web_ingress_policy(db, scope.tenant_id)
            assert (policy.mode, policy.surface) == ("enforce", "web_chat")
            run = await db.get_one(ConversationRun, chat.run_id)
            run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
            await conversation_run_service.transition_run(
                db, run, "interrupted", interrupt_id=slot.id
            )
            [row] = await approvals.record_pending(
                db,
                run,
                [approvals.PendingInterrupt(slot.id, payload)],
                origin=approvals.RunOrigin(),
            )
            approval_id = row.id
            await db.commit()

        async with (
            asyncio.timeout(30),
            asyncio.TaskGroup() as callers,
            chat.sessions.begin() as guard,
        ):
            await guard.get(Tenant, scope.tenant_id, with_for_update=True)
            inbox = callers.create_task(
                chat.client.post(
                    f"/api/approvals/{approval_id}/decision",
                    json={"decisions": [{"type": "approve"}]},
                )
            )
            card = callers.create_task(
                chat.client.post(
                    f"/api/conversations/{chat.conversation_id}/ag-ui/runs",
                    json={
                        "threadId": str(chat.conversation_id),
                        "runId": "moldy-card",
                        "messages": [],
                        "resume": [
                            {
                                "interruptId": slot.id,
                                "status": "resolved",
                                "payload": {"decisions": [{"type": "reject"}]},
                            }
                        ],
                    },
                )
            )
            while await guard.scalar(_BLOCKED) != 2:
                assert not inbox.done() and not card.done()
                await guard.execute(text("SELECT pg_stat_clear_snapshot()"))
                await asyncio.sleep(0.01)

    answers = {"inbox": inbox.result(), "chat": card.result()}
    assert sorted(answer.status_code for answer in answers.values()) == [200, 409], {
        name: answer.text for name, answer in answers.items()
    }
    [winner] = [name for name, answer in answers.items() if answer.status_code == 200]
    async with chat.sessions() as db:
        child = (
            await db.scalars(
                select(ConversationRun).where(ConversationRun.parent_run_id == chat.run_id)
            )
        ).one()
        row = await db.get_one(ApprovalRequest, approval_id)
        assert (row.channel, row.status, row.decision_no, row.resumed_run_id) == (
            winner,
            "approved" if winner == "inbox" else "rejected",
            1,
            child.id,
        )
    wake.assert_awaited_once_with(child.id)
