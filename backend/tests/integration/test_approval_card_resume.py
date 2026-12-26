"""Settings that change while an approval card waits never move its answer to another call."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage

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
APPROVE, REJECT = {"type": "approve"}, {"type": "reject", "message": "no"}
SEND, DELETE, SEARCH = "send_mail", "delete_mail", "search_mail"


async def _nothing(chat: Chat) -> None:
    return None


async def _relaxed(chat: Chat) -> None:
    await chat.set_tool(SEND, approval_default={"mode": "never"})


async def _swapped(chat: Chat) -> None:
    await _relaxed(chat)
    await chat.set_tool(SEARCH, approval_default={"mode": "always"})


async def _level_blocked(chat: Chat) -> None:
    await chat.company_level("block")


async def _unlinked(chat: Chat) -> None:
    await chat.unlink(DELETE)


async def _off(chat: Chat) -> None:
    for kind in ("mcp", "tool"):
        await chat.company_tool_off(f"{kind}:{chat.tools[SEND]}")


CASES: dict[str, tuple[list[str], Any, list[dict[str, Any]], list[str]]] = {
    "unchanged": ([SEND], _nothing, [APPROVE], [SEND]),
    "relaxed-rejected": ([SEND], _relaxed, [REJECT], []),
    "company-turned-off": ([SEND], _off, [APPROVE], []),
    "company-blocked": ([SEND], _level_blocked, [APPROVE], []),
    "one-relaxed": ([SEND, DELETE], _relaxed, [APPROVE, REJECT], [SEND]),
    "one-removed": ([SEND, DELETE], _unlinked, [APPROVE, APPROVE], [SEND]),
    "swapped-approved": ([SEND, SEARCH], _swapped, [APPROVE], [SEND]),
    "swapped-rejected": ([SEND, SEARCH], _swapped, [REJECT], []),
}


@pytest.mark.parametrize("path", ["contract", "lease"])
@pytest.mark.parametrize("kind", ["mcp", "http"])
@pytest.mark.parametrize("who", ["root", "child"])
@pytest.mark.parametrize("case", list(CASES))
async def test_an_answer_reaches_only_the_calls_its_card_showed(
    monkeypatch: pytest.MonkeyPatch, case: str, who: str, kind: str, path: str
) -> None:
    names, change, answer, ran = CASES[case]
    fallback = path == "lease" and (who, kind) == ("child", "mcp")
    asked = [name for name in names if kind == "http" or name != SEARCH]
    if kind == "http" and SEARCH in names:
        if answer == [APPROVE]:
            answer = [APPROVE, REJECT]
        else:
            answer, ran = [REJECT, APPROVE], [SEARCH]
    seen: list[str] = []

    def answered(path: str) -> tuple[int, bytes]:
        seen.append(path)
        return 200, b"{}"

    with mail_server(seen, *names) as url:
        async with web_server(answered) as web, open_chat(monkeypatch) as chat:
            if who == "child":
                await chat.add_child()
            if path == "lease":
                await chat.use_leases()
            trust_read_only(monkeypatch, url)
            if kind == "mcp":
                await chat.add_mcp(url, *names)
                args = {"to": "kim"}
            else:
                await chat.add_http(web, *names)
                args = {}
            if change in (_relaxed, _swapped, _unlinked):
                await chat.company_level("approval_relaxable")

            asks = tool_calls(*((name, args) for name in names))
            task = {"description": "mail", "subagent_type": chat.child}
            if who == "child":
                delegate = tool_calls(("task", task), prefix="task")
                chat.script([delegate, AIMessage("done")], [asks, AIMessage("mailed")])
            else:
                chat.script([asks, AIMessage("done")])
            run = await chat.start()
            assert run.status == "interrupted", (run.error_code, run.error_message)
            assert await chat.asked() == asked
            if fallback:
                assert chat.leases == 0
                assert any(reason.endswith(":child_mcp") for reason in FALLBACKS), dict(FALLBACKS)
            else:
                assert (chat.leases > 0) == (path == "lease"), dict(FALLBACKS)

            await change(chat)
            chat.script([AIMessage("done")], [AIMessage("mailed")] if who == "child" else [])
            run = await chat.answer(*answer)

    assert (run.status, run.error_code) == ("completed", None)
    assert seen == ran


@pytest.mark.parametrize("path", ["contract", "lease"])
@pytest.mark.parametrize(("before", "after"), [(None, 130), (90, 120), (90, None)])
async def test_resume_keeps_approval_after_changing_server_timeout(
    monkeypatch: pytest.MonkeyPatch, path: str, before: int | None, after: int | None
) -> None:
    from app.models.mcp_server import McpServer
    from app.models.mcp_tool import McpTool

    seen: list[str] = []
    with mail_server(seen, SEND) as url:
        async with open_chat(monkeypatch) as chat:
            if path == "lease":
                await chat.use_leases()
            trust_read_only(monkeypatch, url)
            await chat.add_mcp(url, SEND)

            async def set_timeout(value: int | None) -> None:
                async with chat.sessions() as db:
                    row = await db.get_one(McpTool, chat.tools[SEND])
                    server = await db.get_one(McpServer, row.server_id)
                    server.call_timeout_seconds = value
                    await db.commit()

            await set_timeout(before)
            chat.script([tool_calls((SEND, {"to": "kim"})), AIMessage("done")])
            paused = await chat.start()
            assert paused.status == "interrupted"
            assert await chat.asked() == [SEND]
            assert (chat.leases > 0) == (path == "lease")
            await set_timeout(after)
            chat.script([AIMessage("done")])
            run = await chat.answer(APPROVE)
    assert (run.status, run.error_code) == ("completed", None)
    assert seen == [SEND]
