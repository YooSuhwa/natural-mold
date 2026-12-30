from uuid import uuid4

import pytest
from sqlalchemy import select

from app.authz.conversation_run_scope import RunConversationTarget, RunExecutionTarget
from app.chat_recovery.fence import fence_for_run
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked, reserve_dispatch
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Continuation
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import conversation_run_queue_service as queue
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_transitions import _transition_to_running
from tests.execution_contract.test_chat import CTX, submit
from tests.integration._seed import seed_conversation_with_agent


async def start(db):
    cid = await seed_conversation_with_agent()
    item = await submit(db, cid)
    await db.commit()
    bound = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert bound and bound.run.agent_id
    run = bound.run
    assert run.agent_id
    await db.commit()
    target = RunExecutionTarget(run.id, RunConversationTarget(cid, run.agent_id, CTX))
    started, ok = await _transition_to_running(target, worker_instance_id="worker")
    assert started and ok
    await db.refresh(run)
    return item, run, fence_for_run(started)


async def test_connection_is_not_an_approval(db):
    item, run, _ = await start(db)
    await transition_run(db, run, "interrupted", interrupt_id="auth")
    wait = ToolConnectionWait(
        tenant_id=CTX.tenant_id,
        org_id=CTX.org_id,
        user_id=CTX.user_id,
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        target_kind="checkpoint",
        source_run_id=run.id,
        status="continuing",
        lease_token=uuid4(),
        slots=[{"interrupt_id": "auth"}],
    )
    db.add(wait)
    await db.commit()
    from app.services.execution_contract.chat import continuing_connection

    assert wait.lease_token and run.agent_id
    with continuing_connection(wait.id, wait.lease_token):
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=run.conversation_id,
                root_agent_id=run.agent_id,
                context=CTX,
                source="chat",
                run_source="resume",
                parent_run_id=run.id,
                input_preview=None,
                interrupt_id="auth",
            ),
        )
    await db.commit()
    row = (
        await db.scalars(select(Continuation).where(Continuation.resumed_run_id == accepted.run_id))
    ).one()
    assert (row.wait_kind, row.wait_ref, row.request_id) == (
        "connection",
        str(wait.id),
        item.execution_request_id,
    )


async def test_uncredentialed_mcp_destination_change_before_dispatch(db):
    _, run, fence = await start(db)
    server = McpServer(
        tenant_id=CTX.tenant_id,
        org_id=CTX.org_id,
        user_id=CTX.user_id,
        name="server",
        transport="sse",
        url="https://example.org/a",
        registration_state="approved",
    )
    db.add(server)
    await db.flush()
    tool = McpTool(server_id=server.id, name="lookup", review_state="approved")
    db.add(tool)
    await db.flush()
    db.add(AgentMcpToolLink(agent_id=run.agent_id, mcp_tool_id=tool.id, required=True))
    await db.commit()
    from dataclasses import replace

    from app.authz.execution_pins import DefinitionPin

    pin = DefinitionPin.mcp(CTX.tenant_id, tool, server, True)
    fence = replace(fence, credentials=(pin,))
    assert await reserve_dispatch(fence, ToolDispatch("one", "lookup", "a" * 64, True)) is None
    server.url = "https://example.org/b"
    await db.commit()
    with pytest.raises(ToolRecoveryBlocked):
        await reserve_dispatch(fence, ToolDispatch("two", "lookup", "b" * 64, True))


async def test_browser_zone_is_pinned_on_acceptance(db, monkeypatch):
    from app.config import settings
    from app.models.execution_contract import ExecutionRequest

    monkeypatch.setattr(settings, "basic_tools_v2", True)
    db.info["browser_timezone"] = "America/New_York"
    item, run, _ = await start(db)
    db.info["browser_timezone"] = "Asia/Tokyo"
    request = await db.get_one(ExecutionRequest, item.execution_request_id)
    assert request.timezone == "America/New_York"
    assert run.metadata_json
    assert run.metadata_json["basic_tools_v2"][2] == request.timezone


async def test_a_run_that_no_browser_asked_for_keeps_the_zone_of_the_last_question(db):
    db.info["browser_timezone"] = "America/New_York"
    _, asked, _ = await start(db)
    assert asked.agent_id
    await transition_run(db, asked, "completed")
    del db.info["browser_timezone"]
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=asked.conversation_id,
            root_agent_id=asked.agent_id,
            context=CTX,
            source="chat",
            input_preview=None,
            run_metadata={"inbox_source": "team_message"},
        ),
    )
    started = await db.get_one(ConversationRun, accepted.run_id)
    assert started.execution_contract_version == 1
    assert started.metadata_json["basic_tools_v2"][2] == "America/New_York"
