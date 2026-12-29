"""One failed subagent answers its parent; what is about the run itself still ends it."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.errors import GraphRecursionError
from sqlalchemy import select

from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.child_failures import child_failure
from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.runtime.repeated_steps import STOP_AT
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.models.conversation import Conversation
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_journal import JournalEntry, read_journal_page
from tests.authz import prepared_entry_testkit as ekit
from tests.authz import prepared_materialization_testkit as kit
from tests.conftest import TestSession
from tests.feature_setting_helpers import enable_child_instructions

REQUEST = httpx2.Request("POST", "https://api.example.test/v1/chat")
SERVER = openai.InternalServerError(
    "secret detail", response=httpx2.Response(500, request=REQUEST), body=None
)
TIMEOUT = openai.APITimeoutError(request=REQUEST)
SAME = [
    AIMessage("", tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": f"k{i}"}])
    for i in range(STOP_AT * 2)
]


@dataclass
class After:
    """A model turn that ends this way once so many turns of the other subagent are done."""

    turns: int
    end: Exception


@dataclass
class Seen:
    run: ConversationRun
    tasks: dict[str, str]
    results: dict[str, ToolMessage]
    frames: list[str]


async def _frames(run_id: Any) -> list[str]:
    """What the screen is told about the subagents, read in short pages."""
    entries: list[JournalEntry] = []
    more = True
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, run_id)
        chat = await db.get_one(Conversation, run.conversation_id)
        while more:
            page = await read_journal_page(
                db, conversation=chat, physical_run_id=run.id, after=len(entries), limit=8
            )
            assert page.entries and not page.gap
            entries += page.entries
            more = page.has_more
    projector = AgUiV1Projector(
        thread_id=str(run.conversation_id), run_id=str(run.id), defer_terminal=True
    )
    frames = [f for entry in entries for e in entry.events for f in projector.project(e)]
    frames += projector.finish(run.status, error_code=run.error_code)
    return [f.type.value for f in frames if f.type.value.startswith("SUBAGENT_")]


async def _run(db, tmp_path, monkeypatch, child: list[Any], tasks: int = 1, tracked=True) -> Seen:
    """A run whose root hands out ``tasks`` jobs at once, then answers."""
    enable_child_instructions(monkeypatch, tracked)
    harness = await ekit.setup(db, tmp_path, monkeypatch, [], with_child=True, admit_chat=True)
    seeded = harness.seeded
    calls = [
        call for i in range(tasks) for call in kit.task_call(seeded.child_name, f"t{i}").tool_calls
    ]
    harness.factory.scripts = {
        seeded.root_model: [AIMessage("", tool_calls=calls), AIMessage("마무리했어요")],
        seeded.child_model: [],
    }
    original, turns, done = ekit.RecordingModel._agenerate, iter(child), 0
    progress = asyncio.Condition()

    async def generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kw: Any):
        nonlocal done
        if self._tag != seeded.child_model:
            return await original(self, messages, stop, run_manager, **kw)
        turn = next(turns)
        if isinstance(turn, After):
            others = turn.turns
            async with progress:
                await progress.wait_for(lambda: done >= others)
            turn = turn.end
        if isinstance(turn, Exception):
            raise turn
        async with progress:
            done += 1
            progress.notify_all()
        return ChatResult(generations=[ChatGeneration(message=turn)])

    monkeypatch.setattr(ekit.RecordingModel, "_agenerate", generate)
    row = await ekit.run_through_worker(
        harness,
        seeded.run_id,
        await ekit.entry_cfg(harness),
        {"messages": [{"role": "user", "content": "조사해 줘"}]},
        execute_agent_stream_langgraph,
    )
    async with TestSession() as session:
        rows = (await session.scalars(select(ConversationChildTask))).all()
    results = {
        message.tool_call_id: message
        for batch in ekit.SEEN
        for message in batch
        if isinstance(message, ToolMessage)
    }
    statuses = {row.tool_call_id: row.status for row in rows}
    return Seen(row, statuses, results, await _frames(seeded.run_id))


@pytest.mark.parametrize("tracked", [True, False], ids=["tracked", "untracked"])
@pytest.mark.parametrize(
    ("child", "reason"),
    [
        ([TIMEOUT] * 3, "모델"),
        ([SERVER] * 3, "모델"),
        ([GraphRecursionError("too many")], "호출 한도"),
        (SAME, "되풀이"),
    ],
    ids=["timeout", "server", "call-limit", "repeated"],
)
async def test_the_parent_reads_the_failure_and_finishes(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, child, reason, tracked
) -> None:
    seen = await _run(db, tmp_path, monkeypatch, child, tracked=tracked)
    assert (seen.run.status, seen.run.error_code) == ("completed", None)
    assert seen.tasks == ({"t0": "failed"} if tracked else {})
    result = seen.results["t0"]
    assert result.status == "error" and reason in result.text
    assert "secret detail" not in result.text and "이미 처리된 내용" in result.text
    assert seen.frames == ["SUBAGENT_STARTED", "SUBAGENT_ERROR"]


async def test_a_finished_sibling_keeps_its_result(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
) -> None:
    child = [AIMessage("첫 번째 결과"), *[After(1, TIMEOUT)] * 3]
    seen = await _run(db, tmp_path, monkeypatch, child, tasks=2)
    assert seen.run.status == "completed"
    assert sorted(seen.tasks.values()) == ["completed", "failed"]
    assert sorted(result.status for result in seen.results.values()) == ["error", "success"]
    assert sorted(seen.frames[-2:]) == ["SUBAGENT_ERROR", "SUBAGENT_FINISHED"]


@pytest.mark.parametrize(
    "error",
    [
        ValueError("bug"),
        DispatchDeniedError("tenant_suspended"),
        ToolRecoveryBlocked("recovery_effect_unconfirmed"),
        asyncio.CancelledError(),
        openai.AuthenticationError("no", response=httpx2.Response(401, request=REQUEST), body=None),
    ],
    ids=["bug", "suspended", "unknown-write", "stopped", "sign-in"],
)
def test_what_concerns_the_run_is_not_answered(error) -> None:
    assert child_failure(error, "t1") is None
