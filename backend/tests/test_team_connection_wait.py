"""A chat that read a helper's report waits for a missing connection like any other chat."""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.types import interrupt

from app.agent_runtime import basic_tools
from app.config import settings
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_requests import misfit_thinking
from tests.conftest import TestSession
from tests.test_team_in_chats import TeamChat
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team
from tests.test_tool_connection_wait_check_p9 import _reload, _tool
from tests.test_tool_connection_wait_check_p9 import leader as leader
from tests.test_tool_connection_wait_checkpoint_p15 import FLAGS, _auth, _connect, _tick, _waits


async def test_the_answer_goes_on_by_itself_once_the_tool_is_connected(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    for name in (*FLAGS, "tool_connection_runtime_enabled"):
        monkeypatch.setattr(settings, name, True)
    async with TestSession() as db:
        tool = await _tool(db, chat.id, required=False)
    now = basic_tools.build_temporal_context

    def asks_first(**zone: Any) -> dict[str, Any]:
        interrupt(_auth(tool))
        return now(**zone)

    monkeypatch.setattr(basic_tools, "build_temporal_context", asks_first)
    team.told([THINKING, tool_use("current_datetime", {}, "toolu_when")])
    refused = await chat.ask("시장 조사")
    assert refused.status == "interrupted" and await team.states() == ["consumed"]

    chat.wire.script = [[THINKING, text("정리했습니다.")]]
    async with TestSession() as db:
        (wait,) = await _waits(db, refused.id)
        assert (wait.target_kind, wait.status) == ("checkpoint", "verifying")
        await _connect(db, wait.id, tool)
        await _tick()
        done = await _reload(db, wait)
        assert (done.status, done.continuation) == ("released", "resumed")
    resumed = await chat.last_run()

    assert (resumed.parent_run_id, resumed.status) == (refused.id, "completed")
    assert team.times() == [0, 1, 1]
    assert not misfit_thinking(chat.requests)
