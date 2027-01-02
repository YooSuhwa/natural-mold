"""A Room tells an agent its shared memo behind the instructions, not as a call it made."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agent_runtime.runtime import shared_memo
from app.models.memory import AgentMemorySettings
from tests.claude_requests import misfit_thinking, rewritten, uncached_ends
from tests.conftest import TestSession
from tests.rooms.test_room_instruction_placement import RoomWork, completed_local_run, scene, work

__all__ = ["completed_local_run", "scene", "work"]

MEMO = "Weekly notes are due on Thursday."


@pytest.mark.parametrize("governed", [False, True], ids=["file", "governed"])
async def test_every_request_has_it_behind_the_instructions(
    work: RoomWork, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, governed: bool
) -> None:
    """A Room stops at a call of a tool that it did not offer."""
    monkeypatch.setattr(shared_memo, "shared_runs_enforced", lambda: governed)
    agent = work.scene.agents[0].id
    async with TestSession() as db:
        db.add(AgentMemorySettings(agent_id=agent, shared_memo_enabled=True))
        await db.commit()
    folder = tmp_path / "data" / "agents" / str(agent)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "AGENTS.md").write_text(MEMO)

    attempt = await work.ask("Summarize the first draft")
    await work.go_on(attempt, "Add the second note")

    first, second = work.wire.requests
    for check in (rewritten, misfit_thinking, uncached_ends):
        assert not check([first, second])
    for request in (first, second):
        *_, last = request["system"]
        assert MEMO in last["text"] and "cache_control" not in last
        assert MEMO not in str(request["messages"])
