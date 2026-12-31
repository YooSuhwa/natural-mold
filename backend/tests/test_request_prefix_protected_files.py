"""A chat that may not keep originals goes on after a file left its requests."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete

from app.agent_runtime import document_tools
from app.config import settings
from app.models.message_attachment import MessageAttachment
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from app.schemas.conversation_graph_input import LEFT_OUT_FILES_CHANNEL
from app.services.document_jobs import DocumentJobs
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_chat import ClaudeChat
from tests.claude_requests import misfit_thinking
from tests.conftest import TestSession
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_document_history import SHEET
from tests.test_document_jobs import office
from tests.test_request_prefix_files import _results, _set_model, _upload, _whole
from tests.test_request_prefix_files import chat as chat

NAMES = ("하나", "둘", "셋")


async def _keep_no_originals(on_detection: DetectionAction) -> None:
    async with TestSession() as db:
        rules = ConversationGateConfig(
            web_mode="enforce", on_detection=on_detection, prohibit_original=True
        )
        await _publish_policy(db, rules)


async def _ask_about_each(chat: ClaudeChat) -> None:
    """The third file leaves no room for the first."""
    await _set_model(context_window=130_000)
    for name in NAMES:
        body = f"{name} 시작\n" + "가나다라마바사\n" * 4_000
        file = await _upload(chat, f"{name}.txt", body)
        await chat.ask(f"{name} 파일이야", attachmentIds=[file])


async def _places(chat: ClaudeChat) -> dict[str, Any]:
    saved = await chat.saver.aget_tuple(chat._thread)
    assert saved
    return saved.checkpoint["channel_values"].get(LEFT_OUT_FILES_CHANNEL) or {}


@pytest.mark.parametrize("on_detection", ["redact", "block"])
@pytest.mark.parametrize("later", [False, True])
async def test_a_file_that_left_for_room(
    chat: ClaudeChat, on_detection: DetectionAction, later: bool
) -> None:
    if not later:
        await _keep_no_originals(on_detection)
    await _ask_about_each(chat)
    if later:
        await _keep_no_originals(on_detection)
    await chat.ask("고마워")
    await chat.ask("이어서 해 줘")

    assert "하나 시작" not in _whole(chat.requests[-1]) and "셋 시작" in _whole(chat.requests[-1])
    assert len(await _places(chat)) == 1
    assert not misfit_thinking(chat.requests)


@pytest.mark.parametrize("on_detection", ["redact", "block"])
@pytest.mark.parametrize("later", [False, True])
async def test_a_lookup_that_could_not_be_repeated(
    chat: ClaudeChat,
    monkeypatch: pytest.MonkeyPatch,
    on_detection: DetectionAction,
    later: bool,
) -> None:
    monkeypatch.setattr(document_tools, "_LOOK_AGAIN_AFTER", 0)
    monkeypatch.setattr(settings, "document_parse_formats", "xlsx")
    monkeypatch.setattr(DocumentJobs, "sheet", AsyncMock(return_value="표의 내용"))
    if not later:
        await _keep_no_originals(on_detection)
    file = await _upload(chat, "book.xlsx", office("xlsx"), SHEET)
    cells = tool_use(
        "read_sheet", {"alias": "doc1", "sheet": "판매", "address": "A1:B5"}, "toolu_s"
    )
    chat.wire.script = [[THINKING, cells], [THINKING, text("읽었습니다")]]
    await chat.ask("표를 읽어 줘", attachmentIds=[file])
    assert "표의 내용" in _results(chat.requests[-1])[0]
    monkeypatch.setattr(DocumentJobs, "sheet", AsyncMock(side_effect=TimeoutError()))
    await chat.ask("고마워")
    if later:
        await _keep_no_originals(on_detection)
    await chat.ask("이어서 해 줘")
    await chat.ask("끝났어")

    assert "Look it up again if you need it" in _results(chat.requests[-1])[0]
    assert list((await _places(chat)).values()) == ["unread"]


@pytest.mark.parametrize("on_detection", ["redact", "block"])
@pytest.mark.parametrize("steers", [True, False])
async def test_every_file_was_removed(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, on_detection: DetectionAction, steers: bool
) -> None:
    """Without files and without instructions that bring them, the graph has no such state."""
    monkeypatch.setattr(settings, "chat_steer_attachments_enabled", steers)
    await _keep_no_originals(on_detection)
    await _ask_about_each(chat)
    assert await _places(chat)
    async with TestSession() as db:
        await db.execute(delete(MessageAttachment))
        await db.commit()
    await chat.ask("고마워")
    await chat.ask("이어서 해 줘")
    assert not any(f"{name} 시작" in _whole(chat.requests[-1]) for name in NAMES)


async def test_a_helper_of_the_chat(chat: ClaudeChat) -> None:
    await _keep_no_originals("redact")
    helper = await chat.add_helper()
    await _ask_about_each(chat)
    task = tool_use("task", {"description": "조사해 줘", "subagent_type": helper}, "toolu_task")
    chat.wire.script = [[THINKING, task], [THINKING, text("찾은 내용")], [THINKING, text("끝")]]
    await chat.ask("도우미에게 맡겨 줘")
    await chat.ask("고마워")
    assert "찾은 내용" in _whole(chat.requests[-1]) and len(await _places(chat)) == 1
