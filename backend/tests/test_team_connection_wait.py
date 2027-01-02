"""A chat that read a helper's report waits for a missing connection like any other chat."""

from __future__ import annotations

import pytest

from app.config import settings
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_requests import misfit_thinking
from tests.conftest import TestSession
from tests.test_fixed_tool_definitions import cards as cards
from tests.test_team_in_chats import TeamChat
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team
from tests.test_team_withdrawn_in_chats import _switch
from tests.test_tool_connection_wait_check_p9 import _reload, _tool
from tests.test_tool_connection_wait_check_p9 import leader as leader
from tests.test_tool_connection_wait_checkpoint_p15 import _connect, _tick, _waits


@pytest.mark.parametrize("team", ["prepared"], indirect=True)
@pytest.mark.parametrize("allowed", [True, False])
async def test_the_answer_goes_on_by_itself_once_the_tool_is_connected(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, cards: None, allowed: bool
) -> None:
    """Also of a later question, when the report may not be read any more."""
    chat = team.chat
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)
    async with TestSession() as db:
        tool = await _tool(db, chat.id, required=False)
    look = [THINKING, tool_use(tool.name, {}, "toolu_look")]
    if allowed:
        team.told(look)
    else:
        team.told([THINKING, text("보고를 읽었습니다.")])
        await chat.ask("시장 조사")
        await _switch(False)
        chat.wire.script = [look]
    refused = await chat.ask("시장 조사" if allowed else "찾아봐")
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
    assert team.times() == ([0, 1, 1] if allowed else [0, 1, 0, 0])
    assert not misfit_thinking(chat.requests)
