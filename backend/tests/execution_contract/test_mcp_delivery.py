"""Exercise the chat receipt boundary with a real loopback MCP transport."""

import os
from dataclasses import replace

import pytest
from fastmcp import FastMCP
from langchain_core.tools import StructuredTool
from sqlalchemy import select

from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.authz.execution_pins import DefinitionPin
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.mcp.invocation import call_mcp_tool_once
from app.mcp.sdk import ToolAnsweredError
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.execution_contract import Attempt
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from tests.execution_contract.test_chat import CTX
from tests.execution_contract.test_tool_plans import start
from tests.mcp_http_fixture import serve
from tests.test_chat_recovery_tool_receipts import answer, request

KNOWN = {
    "none": "accepted",
    "answered": "[MCP Tool Error] submit_ticket: sold out",
    "read": "[MCP Tool Error] submit_ticket: no answer within 30 seconds",
}


@pytest.mark.parametrize("loss", [*KNOWN, "adapter", "socket"])
async def test_completed_or_uncertain_mcp_write_never_resends(db, monkeypatch, loss):
    """Only a call whose outcome is unknown stops the chat: not an error that the server
    answered, and not a lost answer of a tool that only reads."""
    lost = loss not in KNOWN
    if os.environ.get("MCP_RUNTIME_TEST_URL"):
        monkeypatch.setattr(settings, "mcp_gateway_enabled", True)
        monkeypatch.setattr(settings, "mcp_runtime_url", os.environ["MCP_RUNTIME_TEST_URL"])
        monkeypatch.setattr(
            settings, "mcp_runtime_token_secret", os.environ["MCP_RUNTIME_TEST_SECRET"]
        )
    else:
        monkeypatch.setattr(settings, "mcp_gateway_enabled", False)
    _, run, fence = await start(db)
    calls = []
    responses = []
    remote = FastMCP("local-test")

    @remote.tool
    def submit_ticket(title: str) -> str:
        calls.append(title)
        return "accepted"

    with serve(remote, truncate=b"accepted" if loss == "socket" else None) as (url, log):
        server = McpServer(
            tenant_id=CTX.tenant_id,
            org_id=CTX.org_id,
            user_id=CTX.user_id,
            name="tickets",
            transport="streamable_http",
            url=url,
            registration_state="approved",
        )
        db.add(server)
        await db.flush()
        tool = McpTool(server_id=server.id, name="submit_ticket", review_state="approved")
        db.add(tool)
        await db.flush()
        db.add(AgentMcpToolLink(agent_id=run.agent_id, mcp_tool_id=tool.id, required=True))
        await db.commit()
        pin = DefinitionPin.mcp(CTX.tenant_id, tool, server, True)
        fence = replace(fence, credentials=(pin,))

        async def send(title: str) -> str:
            result = await call_mcp_tool_once(
                transport=server.transport,
                url=url,
                headers=None,
                tool_name=tool.name,
                arguments={"title": title},
            )
            responses.append(result["success"])
            if not result["success"]:
                raise RuntimeError(result["error"])
            if loss in {"adapter", "read"}:
                raise TimeoutError
            if loss == "answered":
                raise ToolAnsweredError("sold out")
            return result["content"][0]["text"]

        adapter = StructuredTool.from_function(
            coroutine=send, name=tool.name, description="Submit ticket"
        )
        wrapped = MCPToolWithRetry(adapter, retry_delay=0, read_only=loss == "read")
        req = request(wrapped, title="test")

        async def handler(value):
            return answer(value, await wrapped.ainvoke(value.tool_call["args"]))

        dispatch = RecoveryToolMiddleware().awrap_tool_call
        with run_fence_scope(fence):
            if lost:
                with pytest.raises(ToolRecoveryBlocked) as lost_response:
                    await dispatch(req, handler)
                assert lost_response.value.code == "recovery_effect_unconfirmed"
            else:
                result = await dispatch(req, handler)
                assert getattr(result, "content", None) == KNOWN[loss]
            assert calls == ["test"]
            assert responses == [loss != "socket"]
            assert log.truncated == int(loss == "socket")
            requests = len(log.headers)
            assert requests > 0
            stored = (await db.scalars(select(ConversationRunToolReceipt))).one()
            assert stored.status == ("started" if lost else "completed")
            assert stored.result_json is None
            with pytest.raises(ToolRecoveryBlocked) as blocked:
                await dispatch(req, handler)
            assert blocked.value.code == "recovery_effect_unconfirmed"
            server.url = url + "/changed"
            await db.commit()
            other = request(wrapped, title="another")
            other.tool_call["id"] = "next-call"
            with pytest.raises(ToolRecoveryBlocked):
                await dispatch(other, handler)
            assert len(log.headers) == requests and calls == ["test"]
        assert len((await db.scalars(select(Attempt))).all()) == 1
