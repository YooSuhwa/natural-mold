"""A run outlives its failing tools: a dead MCP server, an HTTP error, a lost request."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage

from app.agent_runtime.tool_failures import MAY_HAVE_RUN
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


async def _run(chat: Chat, path: str, *calls: str) -> tuple[str, str | None]:
    """The run's status and error after the model asked for ``calls``; approvals are given."""
    args = {name: {"to": "kim"} if name.endswith("_mail") else {} for name in calls}
    chat.script([tool_calls(*args.items()), AIMessage("done")])
    run = await chat.start()
    if run.status == "interrupted":
        asked = len(await chat.asked())
        chat.script([AIMessage("done")])
        run = await chat.answer(*[{"type": "approve"}] * asked)
    assert (chat.leases > 0) == (path == "lease"), dict(FALLBACKS)
    return run.status, run.error_code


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

    assert ended == ("completed", None)
    assert seen == ["search_mail"]
    assert results["search_mail"][0] == "success"
    status, text = results["send_mail"]
    assert status == "error" and "temporarily unavailable" in text


@pytest.mark.parametrize("path", ["contract", "lease"])
@pytest.mark.parametrize("fault", ["missing", "down", "refused", "lost-read"])
async def test_a_failed_http_tool_does_not_end_the_run(
    monkeypatch: pytest.MonkeyPatch, path: str, fault: str
) -> None:
    status = {"missing": 404, "down": 503}.get(fault)
    answered = (status, b'{"why": 1}') if status else None
    async with web_server(lambda _: answered) as web, open_chat(monkeypatch) as chat:
        if path == "lease":
            await chat.use_leases()
        method = "GET" if fault == "lost-read" else "POST"
        await chat.add_http(NOWHERE if fault == "refused" else web, "crm", method=method)
        ended = await _run(chat, path, "crm")
        result, text = _results(chat).get("crm", ("", ""))

    assert ended == ("completed", None)
    assert result == "error"
    assert (MAY_HAVE_RUN in text) == (fault == "down")


@pytest.mark.parametrize("path", ["contract", "lease"])
async def test_a_write_that_may_have_happened_is_never_called_done(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A chat with receipts stops for a person to look; elsewhere the model is told to look."""
    async with web_server(lambda _: None) as web, open_chat(monkeypatch) as chat:
        if path == "lease":
            await chat.use_leases()
        await chat.add_http(web, "crm")
        ended = await _run(chat, path, "crm")
        results = _results(chat)

    if path == "contract":
        assert ended == ("failed", "recovery_effect_unconfirmed")
    else:
        assert ended == ("completed", None)
        status, text = results["crm"]
        assert status == "error" and MAY_HAVE_RUN in text
