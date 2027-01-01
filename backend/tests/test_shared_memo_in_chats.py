"""The agent's shared memo stands behind the first question of every request, and nowhere else."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from sqlalchemy import select

from app.agent_runtime.runtime import shared_memo
from app.agent_runtime.runtime.model_response_content import with_instruction
from app.agent_runtime.runtime.shared_memo_middleware import SharedMemoMiddleware
from app.database import Base
from app.models.memory import AgentMemorySettings
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from tests.anthropic_wire import THINKING, tool_use
from tests.claude_chat import ClaudeChat, summarize_at
from tests.claude_requests import Request, kept_thinking, misfit_thinking, texts
from tests.conftest import TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_sent_requests import Talk, shared
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_chats import (
    COST,
    RATE,
    SALES,
    _changed_from,
    _use_prepared_runs,
)
from tests.test_request_prefix_chats import chat as chat

type Write = Callable[[ClaudeChat | Talk, str], Any]
MEMO = "주간 회의는 목요일 오후 2시"
FRAME = "<shared_agent_notes>"
on_both_paths = pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])


@pytest.fixture(params=[False, True], ids=["file", "governed"])
def write(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Write:
    """Switches the memo on with a text. Before the company's rules apply it is a file."""
    monkeypatch.setattr(shared_memo, "shared_runs_enforced", lambda: request.param)

    async def written(chat: ClaudeChat | Talk, words: str) -> None:
        agent = chat.agent_id if isinstance(chat, ClaudeChat) else UUID(chat.address["agent_id"])
        async with TestSession() as db:
            row = await db.scalar(
                select(AgentMemorySettings).where(AgentMemorySettings.agent_id == agent)
            )
            row = row or AgentMemorySettings(agent_id=agent)
            row.shared_memo_enabled = True
            db.add(row)
            await db.commit()
        folder = tmp_path / "data" / "agents" / str(agent)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "AGENTS.md").write_text(words)

    return written


governed = pytest.mark.parametrize("write", [True], indirect=True, ids=["governed"])


def _memo(request: Request) -> str | None:
    """What follows the first question, when it is the memo as the result of a read."""
    messages = request["messages"]
    asked = next(
        at
        for at, message in enumerate(messages)
        if message["role"] == "user" and message["content"][0]["type"] == "text"
    )
    placed = ("<recalled_memories", "## 재생성 요청")
    assert not messages[asked]["content"][-1]["text"].startswith(placed)
    pair = messages[asked + 1 : asked + 3]
    if not pair or pair[0]["content"][0].get("name") != "read_file":
        return None
    call, result = pair
    [read], [answer, *_] = call["content"], result["content"]
    assert read["id"] == answer["tool_use_id"]
    _, _, *words, _ = answer["content"][0]["text"].split("\n")
    return "\n".join(words)


@pytest.fixture(autouse=True)
def first_answer(request: pytest.FixtureRequest) -> None:
    """The first question gets a tool call too, though its request ends with a result."""
    if "chat" in request.fixturenames:
        wire = request.getfixturevalue("chat").wire
        wire.script = [[THINKING, tool_use("current_datetime", {}, "toolu_first")]]


@on_both_paths
async def test_every_request_has_it_behind_the_first_question(
    chat: ClaudeChat, write: Write, prepared: bool
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    await write(chat, MEMO)
    for question in (SALES, COST, RATE):
        await chat.ask(question)

    _changed_from(chat)
    assert [_memo(request) for request in chat.requests] == [MEMO] * 6
    assert all(str(request).count(MEMO) == 1 for request in chat.requests)
    assert texts(chat.requests[-1]).index(SALES) <= 1
    assert len(kept_thinking(chat.requests[-1])) == 5
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


async def test_only_the_model_reads_it(chat: ClaudeChat, write: Write) -> None:
    await write(chat, MEMO)
    await chat.ask(SALES)

    path = f"/api/conversations/{chat.id}"
    link = await chat.client.post(f"{path}/share")
    shown = [
        await chat.client.get(url)
        for url in (
            f"{path}/ag-ui/snapshot",
            f"/api/shares/{link.json()['share_token']}/messages",
        )
    ]
    async with TestSession() as db:
        rows = [
            str([*map(tuple, await db.execute(table.select()))])
            for table in Base.metadata.sorted_tables
        ]
    seen = [str(await chat.stored()), *(answer.text for answer in shown), *rows]
    assert all(answer.is_success and "답변 1" in answer.text for answer in shown)
    for hidden in (MEMO, "shared_memo.md", "sharedmem"):
        assert not any(hidden in one for one in seen)


@pytest.mark.parametrize("words", ["", "  \n"])
async def test_an_empty_memo_sends_nothing(chat: ClaudeChat, write: Write, words: str) -> None:
    await write(chat, words)
    await chat.ask(SALES)

    for request in chat.requests:
        assert _memo(request) is None and "shared_memo" not in str(request["messages"])
        assert FRAME not in str(request["system"])


@pytest.mark.parametrize("write", [False], indirect=True, ids=["file"])
async def test_a_file_with_only_hidden_comments_sends_nothing(
    chat: ClaudeChat, write: Write
) -> None:
    await write(chat, "<!-- 여기에 메모를 적습니다. -->\n")
    await chat.ask(SALES)

    assert [_memo(request) for request in chat.requests] == [None, None]


async def test_any_provider_takes_the_id_of_its_call(chat: ClaudeChat, write: Write) -> None:
    """Mistral takes nine letters or digits, and every other provider takes those as well."""
    await write(chat, MEMO)
    await chat.ask(SALES)

    [call, *_] = [one for one in chat.requests[0]["messages"] if one["role"] == "assistant"]
    assert re.fullmatch("[A-Za-z0-9]{9}", call["content"][0]["id"])


@governed
async def test_a_changed_memo_takes_the_same_place(chat: ClaudeChat, write: Write) -> None:
    await write(chat, MEMO)
    await chat.ask(SALES)
    await write(chat, "회의는 금요일로 옮김")
    await chat.ask(COST)
    await write(chat, "")
    await chat.ask(RATE)

    _changed_from(chat, 2, 4)
    told = [_memo(request) for request in chat.requests]
    assert told == [MEMO] * 2 + ["회의는 금요일로 옮김"] * 2 + [None] * 2


@on_both_paths
@pytest.mark.parametrize("protection", ["redact", "block"])
async def test_a_number_in_it_is_checked_like_before(
    chat: ClaudeChat, write: Write, protection: DetectionAction, prepared: bool
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    await chat.protect(protection)
    await write(chat, f"{MEMO}, 담당자 010-1234-5678")
    if protection == "redact":
        await chat.ask(SALES)
        await chat.ask(COST)
        _changed_from(chat)
        assert {_memo(request) for request in chat.requests} == {f"{MEMO}, 담당자 [전화번호]"}
        assert len(chat.requests) == 4
    else:
        with pytest.raises(AssertionError, match="CONVERSATION_GATE_POLICY_BLOCKED"):
            await chat.ask(SALES)
        assert not chat.requests
    assert "010-1234-5678" not in str(chat.requests) + str(await chat.stored())


@governed
async def test_a_number_added_to_it_later_blocks_the_next_question(
    chat: ClaudeChat, write: Write
) -> None:
    """The memo stands between earlier messages, but it is what somebody writes now."""
    await chat.protect("block")
    await write(chat, MEMO)
    await chat.ask(SALES)
    sent = len(chat.requests)
    await write(chat, f"{MEMO}, 담당자 010-1234-5678")

    with pytest.raises(AssertionError, match="CONVERSATION_GATE_POLICY_BLOCKED"):
        await chat.ask(COST)
    assert len(chat.requests) == sent


async def test_a_summarized_chat_has_it_behind_the_summary(
    chat: ClaudeChat, write: Write, monkeypatch: pytest.MonkeyPatch
) -> None:
    summarize_at(monkeypatch, 9, keep=4)
    await write(chat, MEMO)
    for question in (SALES, COST, RATE):
        await chat.ask(question)

    asked = [one for one in chat.requests if one.get("tools")]
    [summary] = [one for one in chat.requests if not one.get("tools")]
    assert MEMO not in str(summary)
    assert texts(asked[-1])[0].startswith("Here is a summary")
    assert [_memo(request) for request in asked] == [MEMO] * len(asked)
    assert asked[-1]["messages"][1]["content"][0]["name"] == "read_file"


async def test_a_helper_does_not_get_it(chat: ClaudeChat, write: Write) -> None:
    helper = await chat.add_helper()
    await write(chat, MEMO)
    work = {"subagent_type": helper, "description": "비용 자료를 찾아 줘"}
    chat.wire.script = [[THINKING, tool_use("task", work, "toolu_task")]]
    await chat.ask(COST)

    told = [_memo(request) for request in chat.requests]
    assert told == [MEMO, None, None, MEMO]


@on_both_paths
@pytest.mark.parametrize("action", ["redact", "block"])
async def test_a_company_that_keeps_no_originals(
    chat: ClaudeChat, write: Write, action: DetectionAction, prepared: bool
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    async with TestSession() as db:
        rules = ConversationGateConfig(
            web_mode="enforce", prohibit_original=True, on_detection=action
        )
        await _publish_policy(db, rules)
    number = "010-1234-5678" if action == "redact" else ""
    await write(chat, f"{MEMO} {number}")
    for question in (SALES, COST):
        assert (await chat.ask(question)).status == "completed"

    _changed_from(chat)
    told = f"{MEMO} [전화번호]" if number else MEMO
    assert [_memo(request) for request in chat.requests] == [told] * 4
    saved = str(await chat.stored())
    assert MEMO not in saved and "sharedmem" not in saved
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


@on_both_paths
async def test_an_answer_written_again_and_an_edited_question_keep_it(
    chat: ClaudeChat, write: Write, prepared: bool
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    await write(chat, MEMO)
    await chat.ask(SALES)
    await chat.regenerate(SALES)
    await chat.ask(COST)
    await chat.regenerate(COST)
    await chat.edit(COST, RATE)
    await chat.edit(SALES, "처음부터 다시 정리해 줘")

    assert [_memo(request) for request in chat.requests] == [MEMO] * len(chat.requests)
    assert all(str(request).count(MEMO) == 1 for request in chat.requests)
    assert not misfit_thinking(chat.requests)
    assert "sharedmem" not in str(await chat.stored())
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


@pytest.mark.parametrize("protected", [False, True], ids=["open", "protected"])
async def test_a_prepared_run_that_waited_for_approval_goes_on(
    chat: ClaudeChat, write: Write, protected: bool
) -> None:
    await _use_prepared_runs(chat)
    if protected:
        await chat.protect("redact")
    await write(chat, MEMO)
    await chat.ask_before("current_datetime")
    assert (await chat.ask(SALES)).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"
    chat.wire.script = [[THINKING, tool_use("current_datetime", {}, "toolu_second")]]
    assert (await chat.ask(COST)).status == "interrupted"
    assert (await chat.resume({"type": "reject", "message": "안 됩니다"})).status == "completed"

    _changed_from(chat)
    assert [_memo(request) for request in chat.requests] == [MEMO] * 4
    assert {run.llm_path for run in await chat.runs()} == {"lease"}


@pytest.mark.parametrize("started", ["now", "before"], ids=["same-release", "older-release"])
async def test_a_run_that_waited_for_approval_goes_on(
    chat: ClaudeChat, write: Write, monkeypatch: pytest.MonkeyPatch, started: str
) -> None:
    """An older release told the memo in the instructions."""
    await write(chat, MEMO)
    await chat.ask_before("current_datetime")
    with monkeypatch.context() as older:
        if started == "before":
            older.setattr(
                SharedMemoMiddleware, "_request", lambda _, request: with_instruction(request, MEMO)
            )
        assert (await chat.ask(SALES)).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"
    await chat.ask(COST)

    _changed_from(chat, *([1] if started == "before" else []))
    assert [_memo(request) for request in chat.requests[1:]] == [MEMO] * 2


@pytest.mark.parametrize("talk", ["ordinary", "prepared"], indirect=True)
async def test_the_main_chat_reads_it_behind_its_instructions(talk: Talk, write: Write) -> None:
    """It keeps only messages that it has stored, so the memo cannot be one of them."""
    await write(talk, MEMO)
    [first] = await talk.post("안녕하세요")
    [second] = await talk.post("고마워요")

    assert shared(first) == shared(second)
    *_, last = first["system"]
    assert FRAME in last["text"] and MEMO in last["text"] and "cache_control" not in last
    assert MEMO not in str(first["messages"]) + str(second["messages"])


@tool
def current_datetime() -> str:
    """지금 시각을 알려 줍니다."""
    return ""


@pytest.mark.parametrize("tools", [[], [current_datetime]])
def test_a_run_that_cannot_read_files_gets_it_behind_its_instructions(tools: list[Any]) -> None:
    """Providers refuse a call of a tool when the request offers none."""
    asked = [HumanMessage("첫 질문"), AIMessage("답"), HumanMessage("다음 질문")]
    request = ModelRequest(
        model=Any,  # type: ignore[arg-type]
        messages=asked,
        system_message=SystemMessage("지침"),
        tools=tools,
    )
    sent: list[ModelRequest] = []
    SharedMemoMiddleware(MEMO).wrap_model_call(request, sent.append)

    [given] = sent
    assert given.messages == asked and given.system_message
    assert given.system_message.text.startswith("지침") and MEMO in given.system_message.text
