"""A chat whose random ID looks like a person's number, with personal data protected.

About one chat in 35 has such an ID, and it stands in the path of each of the chat's files.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import skill_executor
from app.agent_runtime.skill_executor import SkillRunResult
from app.config import settings
from app.guardrails.actions import label
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.schemas.conversation_gate import DetectionAction
from app.services import skill_usage_service
from tests.agent_avatar_support import png_bytes
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_chat import ClaudeChat
from tests.claude_requests import rewritten
from tests.conftest import TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_reference import _conversation
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_fixed_tool_definitions import _install_skill
from tests.test_moldy_main_skills import attach_documents, make_document, skill_file
from tests.test_moldy_sent_requests import Talk, protect, told
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_chats import COST, RATE, SALES, _changed_from
from tests.test_request_prefix_chats import chat as chat

LIKE_A_NUMBER = [
    pytest.param(UUID("062ff74c-d519-444b-8a21-1f6634bd94b6"), id="postal"),
    pytest.param(UUID("aa020000-0000-4abc-8abc-bafebeefcafe"), id="phone"),
    pytest.param(UUID("abcdefab-1234-4123-8123-456789012345"), id="long"),
]


def _masked(said: str) -> list[str]:
    """What was put in place of a number."""
    marks = {f"[{label(kind)}]" for kind in ("POSTAL_CODE", "PHONE")}
    return sorted(mark for mark in marks if mark in said)


async def _open(chat: ClaudeChat, ident: UUID, action: DetectionAction) -> str:
    async with TestSession() as db:
        agent = await db.get_one(Agent, chat.agent_id)
        assert isinstance(await _conversation(db, agent, "보고서", id=ident), Conversation)
        await db.commit()
    chat.id = ident
    await chat.protect(action)
    return f"/conversations/{ident}/"


@pytest.fixture
async def protected(configured: Any, db: AsyncSession, action: DetectionAction) -> None:
    await protect(db, action)


async def _ask(chat: ClaudeChat, question: str) -> None:
    run = await chat.ask(question)
    while run.status == "interrupted":
        run = await chat.resume({"type": "approve"})


def _use(name: str, number: int, **args: Any) -> list[dict[str, Any]]:
    return [THINKING, tool_use(name, args, f"toolu_{number}")]


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("ident", LIKE_A_NUMBER)
async def test_it_runs_a_skill_and_shows_the_picture(
    chat: ClaudeChat,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ident: UUID,
    action: DetectionAction,
) -> None:
    async def draw(*_: Any, output_dir: Any, **__: Any) -> SkillRunResult:
        (output_dir / "chart.png").write_bytes(png_bytes((16, 16)))
        return SkillRunResult(stdout=f"saved {output_dir}/chart.png", stderr="", returncode=0)

    monkeypatch.setattr(skill_usage_service, "record_chat_execution_nonfatal", AsyncMock())
    monkeypatch.setattr(settings, "conversation_output_dir", str(tmp_path / "made"))
    monkeypatch.setattr(settings, "skill_policy_mode", "legacy")
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr(skill_executor, "_run_sandboxed", draw)
    folder = await _open(chat, ident, action)
    await _install_skill(chat, monkeypatch, ("scripts/draw.py", b"print(1)"))
    shown = f"![image](/api{folder}files/chart.png)"
    await chat.ask(RATE)
    guide = skill_file(chat.requests[0], "budget")
    skill = guide.removesuffix("/SKILL.md")
    chat.wire.script = [
        _use("read_file", 1, file_path=guide),
        _use("execute_in_skill", 2, skill_directory=skill, command="python scripts/draw.py"),
        [THINKING, text(f"그렸습니다.\n\n{shown}")],
        _use("write_file", 3, file_path=f"{folder}memo.md", content="메모"),
        _use("read_file", 4, file_path=f"{folder}memo.md"),
        [THINKING, text(f"{folder}memo.md에 저장했습니다.")],
    ]
    for question in (SALES, COST):
        await _ask(chat, question)
    await chat.ask("고마워요")

    said = str(chat.requests[-1])
    assert _masked(said) == []
    _changed_from(chat)
    assert "Make a table" in said and shown in said and f"{folder}memo.md" in said
    path = f"/api/conversations/{ident}"
    screen = await chat.client.get(f"{path}/ag-ui/snapshot")
    saved = await chat.client.get(f"{path}/messages")
    for answer in (screen, saved):
        assert shown in str([row.get("content") for row in answer.json()["messages"]]).replace(
            "\\n", "\n"
        )


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("ident", LIKE_A_NUMBER)
async def test_a_helper_works_in_the_folder_of_the_chat(
    chat: ClaudeChat, ident: UUID, action: DetectionAction
) -> None:
    helper = await chat.add_helper()
    folder = await _open(chat, ident, action)
    memo = f"{folder}memo.md"
    task = {"subagent_type": helper, "description": f"매출을 찾아 {memo}에 적어 줘"}
    chat.wire.script = [
        _use("task", 1, **task),
        _use("write_file", 2, file_path=memo, content="메모"),
        [THINKING, text(f"{memo}에 적었습니다.")],
        [THINKING, text(f"{memo}에 저장했습니다.")],
    ]
    await _ask(chat, SALES)
    await _ask(chat, COST)

    assert _masked(str(chat.requests)) == []
    given = str(chat.requests[1])
    assert "자료를 찾는 도우미" in given and str(chat.requests).count(memo) > 4


@pytest.fixture
def ident(request: pytest.FixtureRequest) -> Iterator[UUID]:
    """The ID of the first chat that is opened."""
    ids = iter([request.param])

    def give(_mapper: Any, _connection: Any, opened: Conversation) -> None:
        opened.id = opened.id or next(ids, None) or uuid4()

    event.listen(Conversation, "before_insert", give)
    yield request.param
    event.remove(Conversation, "before_insert", give)


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("ident", LIKE_A_NUMBER, indirect=True)
@pytest.mark.parametrize("talk", ["ordinary", "saved key"], indirect=True)
async def test_the_main_chat_makes_a_document(
    ident: UUID,
    protected: None,
    talk: Talk,
    db: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert talk.chat == ident
    await attach_documents(talk, db, monkeypatch, tmp_path)
    await talk.post("안녕하세요")
    await talk.post("보고서를 문서로 만들어 주세요", [make_document(talk)])
    assert (await talk.last()).status == "interrupted"
    (after,) = await talk.reply({"type": "approve"})
    await talk.post("고마워요")

    assert "OUTPUT_FILES: report.docx" in told(after)
    assert not rewritten(talk.wire.requests)
