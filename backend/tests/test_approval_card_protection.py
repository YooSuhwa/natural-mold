"""An approval card of a chat that checks personal data can be answered."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import ToolMessage
from sqlalchemy import select, update

from app.agent_runtime.mcp_auth_context import McpAuthContext, auth_error_result
from app.agent_runtime.mcp_auth_errors import McpAuthError
from app.agent_runtime.runtime.connection_guard_items import auth_interrupt_of
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.policy import GatePolicy
from app.credentials.mcp_oauth_step_up import ScopeChallenge
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.message_event import MessageEventChunk
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from app.tool_gateway.contracts import ToolResult
from app.tool_gateway.gateway import Gateway
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_chat import ClaudeChat
from tests.conftest import TestSession
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_fixed_tool_definitions import WIKI, _connect, _link_services
from tests.test_fixed_tool_definitions import cards as cards
from tests.test_request_prefix_chats import COST, SALES, _changed_from
from tests.test_request_prefix_chats import chat as chat

type Protection = tuple[DetectionAction, bool]

PROTECTIONS: list[Protection] = [
    ("redact", True),
    ("block", True),
    ("redact", False),
    ("block", False),
]
ADDRESS = "https://kim:letmein@mcp.example.com:8443/team-7/mcp?key=plum#top"


async def _wiki_at(address: str, account: str) -> str:
    """The server's id."""
    async with TestSession() as db:
        await db.execute(update(McpServer).values(url=address))
        await db.execute(update(Credential).values(name=account))
        await db.commit()
        return str(await db.scalar(select(McpServer.id)))


async def _snapshot(chat: ClaudeChat) -> dict[str, Any]:
    read = await chat.client.get(f"/api/conversations/{chat.id}/ag-ui/snapshot")
    assert read.status_code == 200, read.text
    return read.json()


async def _protect(chat: ClaudeChat, protection: Protection) -> None:
    """``original`` is whether the chat may keep what was said as it was."""
    action, original = protection
    rules = ConversationGateConfig(
        web_mode="enforce", on_detection=action, prohibit_original=not original
    )
    async with TestSession() as db:
        await _publish_policy(db, rules)


async def _in_checkpoints(chat: ClaudeChat) -> str:
    return "\n".join(
        [str((row.checkpoint, row.pending_writes)) async for row in chat.saver.alist(chat._thread)]
    )


async def _on_screen(chat: ClaudeChat) -> str:
    """The events that were sent and what a reload shows."""
    async with TestSession() as db:
        events = (await db.scalars(select(MessageEventChunk.events))).all()
    assert any(events)
    return f"{events}\n{await _snapshot(chat)}"


@pytest.mark.parametrize("protection", PROTECTIONS)
@pytest.mark.parametrize(("account", "shown"), [("김철수 계정", True), ("kim@example.com", False)])
async def test_a_tool_of_an_ordinary_server_is_approved(
    chat: ClaudeChat,
    monkeypatch: pytest.MonkeyPatch,
    protection: Protection,
    account: str,
    shown: bool,
) -> None:
    await _link_services(chat)
    await _connect()
    await _wiki_at(ADDRESS, account)
    await chat.ask_before(WIKI)
    await _protect(chat, protection)

    async def answer(*_: object) -> ToolResult:
        return ToolResult("success", "백만 원")

    monkeypatch.setattr(Gateway, "execute", answer)
    chat.wire.script = [[THINKING, tool_use(WIKI, {"query": "매출"}, "toolu_wiki")]]
    asked = await chat.ask(SALES)
    assert asked.status == "interrupted"
    [stop] = (await _snapshot(chat))["interrupts"]
    [action] = stop["metadata"]["moldy"]["action_requests"]
    assert action["destination"] == "https://mcp.example.com:8443"
    assert action["args"] == {"query": "매출"}
    assert action.get("account_label") == (account if shown else None)

    done = await chat.resume({"type": "approve"})
    after = await chat.ask(COST)

    assert (done.status, after.status) == ("completed", "completed")
    assert "백만 원" in str(chat.requests[1]["messages"][-1])
    screen, kept = await _on_screen(chat), await _in_checkpoints(chat)
    private = ("letmein", "team-7", "plum")
    assert not [part for part in (*private, "kim@") if part in screen]
    assert not [part for part in private if part in kept]
    assert "kim@" not in kept or protection[1]
    _changed_from(chat)


@pytest.mark.parametrize("protection", PROTECTIONS)
@pytest.mark.parametrize(
    ("scope", "shown"),
    [("https://www.googleapis.com/auth/drive.readonly", True), ("mail kim@example.com", False)],
)
async def test_a_server_that_asks_for_another_permission(
    chat: ClaudeChat,
    monkeypatch: pytest.MonkeyPatch,
    cards: None,
    protection: Protection,
    scope: str,
    shown: bool,
) -> None:
    await _link_services(chat)
    await _connect()
    server = await _wiki_at("https://wiki.example.test/mcp", "위키")
    await _protect(chat, protection)
    context = McpAuthContext(
        server_url="https://wiki.example.test/mcp",
        server_name="Wiki",
        server_id=server,
        credential_id=None,
        credential_mode="per_user",
        fixable_by="me",
        connect_kind="oauth",
        granted_scope=None,
        conversation_id=str(chat.id),
        run_source="CHAT",
        tenant_id=None,
    )
    refusal = McpAuthError(
        "insufficient_scope", 403, challenge=ScopeChallenge(scope, None), call_unsent=True
    )

    async def refuse(*_: object) -> ToolResult:
        content, artifact = await auth_error_result(refusal, context, WIKI)
        return ToolResult("tool_error", content, artifact)

    monkeypatch.setattr(Gateway, "execute", refuse)
    chat.wire.script = [
        [THINKING, tool_use(WIKI, {"query": "매출"}, "toolu_wiki")],
        [text("권한 없이 답했습니다.")],
    ]
    await chat.ask(SALES)
    asked = await chat.resume({"type": "approve"})
    assert asked.status == "interrupted"
    [stop] = (await _snapshot(chat))["interrupts"]
    [item] = stop["metadata"]["moldy"]["items"]
    assert item["connect"] == {"kind": "oauth", **({"scope": scope} if shown else {})}

    done = await chat.resume({"type": "respond", "message": "skip", "attempt": 1})
    after = await chat.ask(COST)

    assert (done.status, after.status) == ("completed", "completed")
    assert "kim@" not in await _on_screen(chat)
    assert "kim@" not in await _in_checkpoints(chat) or protection[1]
    _changed_from(chat)


async def test_a_saved_connection_problem_keeps_the_card_without_personal_data() -> None:
    server = "deadcafe-abcd-4bad-8fac-a01012345678"
    item = {
        "resource_type": "mcp_server",
        "resource_id": server,
        "resource_name": "위키 010-1234-5678",
        "tool_names": [WIKI],
        "fixable_by": "me",
        "connect": {"kind": "oauth"},
    }
    card = {"type": "auth_required", "reason": "expired", "items": [item]}
    problem = {"server_id": server, "reason": "kim@example.com", "interrupt": card}
    saved = ToolMessage(
        "연결할 수 없습니다.",
        id="result",
        name=WIKI,
        tool_call_id="toolu_wiki",
        artifact={"mcp_auth_error": problem, "answer": "kim@example.com"},
    )
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    checked = await safe_history_message(policy, saved, direction="egress")

    assert isinstance(checked, ToolMessage) and list(checked.artifact) == ["mcp_auth_error"]
    assert not [part for part in ("1234-5678", "kim@") if part in repr(checked)]
    asked = auth_interrupt_of(checked)
    assert asked and asked["reason"] == "expired"
    assert asked["items"][0]["resource_id"] == checked.artifact["mcp_auth_error"]["server_id"]
    assert asked["items"][0]["resource_id"] == server
