from __future__ import annotations

from hashlib import sha256

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select

from app.migrations.tool_call_names import _batch
from app.models.mcp_tool import McpTool
from tests.integration.chat_run_support import Chat, mail_server, open_chat, tool_calls, web_server

pytestmark = pytest.mark.integration


async def _migrate_agent(chat: Chat) -> int:
    owner = chat.owner_id or chat.agent_id
    async with chat.sessions() as db:
        conn = await db.connection()
        migrated = await conn.run_sync(_batch, [owner], apply=True)
        assert await conn.run_sync(_batch, [owner], apply=True) == 0
        await db.commit()
    return migrated


@pytest.mark.parametrize("lease", [False, True])
@pytest.mark.parametrize("decision", ["approve", "edit", "reject"])
async def test_resume_uses_the_original_resource_after_a_name_migration(
    monkeypatch: pytest.MonkeyPatch, decision: str, lease: bool
) -> None:
    seen: list[str] = []

    def answered(path: str) -> tuple[int, bytes]:
        seen.append(path)
        return 200, b"{}"

    previous = "send.mail"
    async with web_server(answered) as web, open_chat(monkeypatch) as chat:
        if lease:
            await chat.use_leases()
        await chat.add_http(web, previous)
        chat.script([tool_calls((previous, {})), AIMessage("done")])
        run = await chat.start()
        assert run.status == "interrupted", (run.error_code, run.error_message)
        assert await chat.asked() == [previous]
        assert bool(chat.leases) is lease
        assert await _migrate_agent(chat) == 1
        answer: dict = {"type": decision}
        if decision == "edit":
            answer["edited_action"] = {"name": previous, "args": {}}
        chat.script([AIMessage("done")])
        run = await chat.answer(answer)
    assert (run.status, run.error_code) == ("completed", None)
    assert seen == ([] if decision == "reject" else [previous])


@pytest.mark.parametrize("lease", [False, True])
async def test_two_mcp_servers_resume_only_the_approved_server_after_migration(
    monkeypatch: pytest.MonkeyPatch, lease: bool
) -> None:
    left: list[str] = []
    right: list[str] = []
    name = "send_mail"
    with mail_server(left, name) as first, mail_server(right, name) as second:
        async with open_chat(monkeypatch) as chat:
            if lease:
                await chat.use_leases()
            names = []
            for url in (first, second):
                await chat.add_mcp(url, name)
                async with chat.sessions() as db:
                    server = await db.scalar(
                        select(McpTool.server_id).where(McpTool.id == chat.tools[name])
                    )
                assert server is not None
                if lease:
                    identity = sha256(f"server_id\0{server}".encode()).hexdigest()[:16]
                    names.append(f"srv_{identity}_{name}")
                else:
                    mark = sha256(f"{server}\0{name}".encode()).hexdigest()[:8]
                    names.append(f"mail_{mark}_{name}")
            asks = tool_calls(*((previous, {"to": "kim"}) for previous in names))
            chat.script([asks, AIMessage("done")])
            run = await chat.start()
            assert run.status == "interrupted", (run.error_code, run.error_message)
            assert await chat.asked() == names
            assert bool(chat.leases) is lease
            assert await _migrate_agent(chat) == 2
            chat.script([AIMessage("done")])
            run = await chat.answer({"type": "reject"}, {"type": "approve"})
    assert (run.status, run.error_code) == ("completed", None)
    assert left == []
    assert right == [name]


async def test_child_approval_card_still_resolves_the_child_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def answered(path: str) -> tuple[int, bytes]:
        seen.append(path)
        return 200, b"{}"

    previous = "send.mail"
    async with web_server(answered) as web, open_chat(monkeypatch) as chat:
        await chat.add_child()
        await chat.add_http(web, previous)
        task = {"description": "send a message", "subagent_type": chat.child}
        chat.script(
            [tool_calls(("task", task), prefix="task"), AIMessage("done")],
            [tool_calls((previous, {})), AIMessage("sent")],
        )
        run = await chat.start()
        assert run.status == "interrupted", (run.error_code, run.error_message)
        assert await chat.asked() == [previous]
        assert await _migrate_agent(chat) == 1
        chat.script([AIMessage("done")], [AIMessage("sent")])
        run = await chat.answer({"type": "approve"})
    assert (run.status, run.error_code) == ("completed", None)
    assert seen == [previous]
