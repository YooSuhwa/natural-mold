"""A run outlives its failing tools: a dead MCP server, an HTTP error, a lost request."""

from __future__ import annotations

import pytest
from ag_ui.core import RunErrorEvent
from langchain_core.messages import AIMessage

from app.agent_runtime.ag_ui_v1_outcomes import PendingInterrupts, run_terminal_event
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.chat_recovery.receipts import blocking_receipt_code
from app.models.approval_grant import ApprovalGrant
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.services.prepared_conversation_start import FALLBACKS
from tests.integration.chat_run_support import (
    Chat,
    mail_server,
    open_chat,
    tool_calls,
    trust_read_only,
    web_server,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NOWHERE = "http://127.0.0.1:9"


async def _run(chat: Chat, path: str, *calls: str) -> ConversationRun:
    """The run after the model asked for ``calls``; approvals are given."""
    args = {name: {"to": "kim"} if name.endswith("_mail") else {} for name in calls}
    chat.script([tool_calls(*args.items()), AIMessage("done")])
    run = await chat.start()
    if run.status == "interrupted":
        asked = len(await chat.asked())
        chat.script([AIMessage("done")])
        run = await chat.answer(*[{"type": "approve"}] * asked)
    assert (chat.leases > 0) == (path == "lease"), dict(FALLBACKS)
    return run


def _results(chat: Chat) -> dict[str | None, tuple[str, str]]:
    return {message.name: (message.status, str(message.content)) for message in chat.read}


@pytest.mark.parametrize("path", ["contract", "lease"])
async def test_a_dead_mcp_server_costs_the_run_only_its_own_tools(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    seen: list[str] = []
    with mail_server(seen, "search_mail") as url:
        async with open_chat(monkeypatch) as chat:
            if path == "lease":
                await chat.use_leases()
            trust_read_only(monkeypatch, url)
            await chat.add_mcp(url, "search_mail")
            await chat.add_mcp(f"{NOWHERE}/mcp", "send_mail")
            ended = await _run(chat, path, "search_mail", "send_mail")
            results = _results(chat)

    assert (ended.status, ended.error_code) == ("completed", None)
    assert seen == ["search_mail"]
    assert results["search_mail"][0] == "success"
    status, text = results["send_mail"]
    assert status == "error" and "temporarily unavailable" in text


async def _check_write(chat: Chat, run: ConversationRun, *, answered: bool) -> None:
    async with chat.sessions() as db:
        receipt = await db.get_one(ConversationRunToolReceipt, (run.id, "call-1"))
        assert receipt.resource_key == f"tool:{chat.tools['crm']}"
        assert receipt.approval_grant_id is not None
        grant = await db.get_one(ApprovalGrant, receipt.approval_grant_id)
        assert grant.status == "consumed" and grant.consumed_run_id == run.id
        assert grant.tool_call_id == receipt.tool_call_id
        if answered:
            assert (receipt.status, receipt.outcome) == ("completed", "tool_error")
        else:
            assert (receipt.status, receipt.outcome) == ("started", "unknown")
            assert receipt.result_json is None
            assert await blocking_receipt_code(db, run.id) == "recovery_effect_unconfirmed"


@pytest.mark.parametrize("path", ["contract", "lease"])
@pytest.mark.parametrize("fault", ["missing", "down", "408", "refused", "lost-read"])
async def test_a_failed_http_tool_does_not_end_the_run(
    monkeypatch: pytest.MonkeyPatch, path: str, fault: str
) -> None:
    status = {"missing": 404, "down": 503, "408": 408}.get(fault)
    seen: list[str] = []

    def receive(name: str) -> tuple[int, bytes] | None:
        seen.append(name)
        return (status, b'{"why": 1}') if status else None

    async with web_server(receive) as web, open_chat(monkeypatch) as chat:
        if path == "lease":
            await chat.use_leases()
        method = "GET" if fault == "lost-read" else "POST"
        await chat.add_http(NOWHERE if fault == "refused" else web, "crm", method=method)
        ended = await _run(chat, path, "crm")
        result, text = _results(chat).get("crm", ("", ""))
        if status:
            assert f"HTTP {status}" in text and "why" in text
            await _check_write(chat, ended, answered=True)

    assert seen == ([] if fault == "refused" else ["crm"])
    assert (ended.status, ended.error_code) == ("completed", None)
    assert result == "error"
    assert (MAY_HAVE_RUN in text) == (status in (408, 503))


@pytest.mark.parametrize("path", ["contract", "lease"])
async def test_a_write_that_may_have_happened_is_never_called_done(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Both paths now journal writes, including a run using prepared leases."""
    seen: list[str] = []

    def disconnect(name: str) -> None:
        seen.append(name)

    async with web_server(disconnect) as web, open_chat(monkeypatch) as chat:
        if path == "lease":
            await chat.use_leases()
        await chat.add_http(web, "crm")
        ended = await _run(chat, path, "crm")
        assert (ended.status, ended.error_code) == ("failed", "recovery_effect_unconfirmed")
        assert "crm" not in _results(chat)
        await _check_write(chat, ended, answered=False)
        event = run_terminal_event(
            str(chat.conversation_id),
            str(ended.id),
            ended.status,
            PendingInterrupts(),
            error_code=ended.error_code,
        )
        assert isinstance(event, RunErrorEvent)
        assert event.code == "recovery_effect_unconfirmed"
        assert "Confirm whether" in event.message
    assert seen == ["crm"]
