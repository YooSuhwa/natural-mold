"""The tools for a working document join a chat with the first one it names, and stay."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import runtime_agent_preparation
from app.agent_runtime.document_tools import (
    CONTINUED_RUN,
    NO_WORKING_DOCUMENT,
    NOT_ALONE,
    DocumentTools,
)
from app.chat_recovery.identity import ATTACHMENT_LOADER
from app.config import settings
from app.guardrails.detectors import PACKS, detect
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.schemas.conversation_gate import DetectionAction
from app.services import conversation_run_recovery as recovery
from app.services.artifacts import agent_edits, document_engine
from app.services.chat.attachment_inputs import named_working_document
from app.services.conversation_run_task_registry import RunTaskRegistry
from tests.anthropic_wire import THINKING, text, tool_use
from tests.authz.unit_scope_fixture import unit_context
from tests.claude_chat import ClaudeChat, open_claude_chat
from tests.claude_requests import Request, misfit_thinking, rewritten
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_request_prefix_files import _results, _upload, _whole

WORKING = {"propose_document_edit", "propose_word_conversion", "propose_document_conversion"}
MARKDOWN, PAGE = ("note.md", "text/markdown"), ("page.html", "text/html")
EDIT = {"alias": "doc1", "changes": [{"before": "초안", "value": "최종"}]}
CALLS = {
    "propose_document_edit": EDIT,
    "propose_word_conversion": {"alias": "doc1"},
    "propose_document_conversion": {"alias": "doc1", "target_format": "hwpx"},
}


@pytest.fixture
async def chat(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
    concurrent_sqlite_sessions: None,
) -> AsyncIterator[ClaudeChat]:
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "document_hangul_import_enabled", True)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    monkeypatch.setattr(document_engine, "enabled", lambda _: True)
    monkeypatch.setattr(agent_edits, "async_session", TestSession)
    async with open_claude_chat(client, monkeypatch, tmp_path) as opened:
        yield opened


async def _document(chat: ClaudeChat, kind: tuple[str, str], body: str) -> dict[str, Any]:
    name, mime = kind
    file = await _upload(chat, name, body, mime)
    made = await chat.client.post(
        "/api/documents/working-copies",
        json={
            "source_attachment_id": file,
            "expected_sha256": hashlib.sha256(body.encode()).hexdigest(),
            "target_conversation_id": str(chat.id),
            "request_id": str(uuid.uuid4()),
            "intent": "new",
        },
    )
    assert made.status_code == 201, made.text
    return made.json()


async def _choose(chat: ClaudeChat, document: dict[str, Any]) -> dict[str, Any]:
    """What the screen sends with each question while this is the working document."""
    place = f"/api/conversations/{chat.id}/working-document"
    before = (await chat.client.get(place)).json()["generation"]
    chosen = await chat.client.put(
        place,
        json={
            "artifact_id": document["artifact_id"],
            "pinned_version_id": document["version_id"],
            "policy": "follow",
            "expected_generation": before,
        },
    )
    assert chosen.status_code == 200, chosen.text
    return {"resourceContext": {"resources": [_named(document, chosen.json()["generation"])]}}


def _named(document: dict[str, Any], generation: int | None = None) -> dict[str, Any]:
    ref = {"kind": "artifact", "id": document["artifact_id"], "version_id": document["version_id"]}
    return {**ref, **({"working_generation": generation} if generation else {})}


def _defined(request: Request) -> set[str]:
    return {tool["name"] for tool in request["tools"]} & WORKING


def _changed_once(chat: ClaudeChat, at: int) -> None:
    """Only the request that first names a working document defines other tools."""
    assert tuple(changed := rewritten(chat.requests)) == ((at,) if at else ()), changed
    assert [_defined(request) for request in chat.requests[:at]] == [set()] * at
    first, *later = chat.requests[at:]
    assert _defined(first) == WORKING
    assert all(request["tools"] == first["tools"] for request in later)
    assert not misfit_thinking(chat.requests)


async def test_the_tools_stay_when_the_document_is_let_go_and_another_is_chosen(
    chat: ClaudeChat,
) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n임차료는 삼백만 원입니다\n")
    page = await _document(chat, PAGE, "<p>초안</p>")
    await chat.ask("안녕")
    await chat.ask("이 문서를 읽어 줘", resourceContext={"resources": [_named(note)]})
    chosen = len(chat.requests)
    chat.wire.script = [
        [THINKING, tool_use("propose_document_edit", EDIT, "toolu_edit")],
        [THINKING, text("제안했습니다")],
    ]
    await chat.ask("초안을 최종으로 바꿔 줘", **await _choose(chat, note))
    assert "Draft staged for user review" in _results(chat.requests[-1])[-1]
    await chat.ask("고마워")
    await chat.ask("이 파일도 봐 줘", **await _choose(chat, page))
    await chat.ask("이어서 해 줘")
    _changed_once(chat, chosen)


@pytest.mark.parametrize("protection", [None, "redact", "block"])
async def test_a_call_without_a_chosen_document_says_to_choose_one(
    chat: ClaudeChat, protection: DetectionAction | None
) -> None:
    if protection:
        await chat.protect(protection)
    note = await _document(chat, MARKDOWN, "# 초안\n")
    await chat.ask("읽어 줘", **await _choose(chat, note))
    for name, args in CALLS.items():
        call = tool_use(name, args, f"toolu_{name}")
        chat.wire.script = [[THINKING, call], [THINKING, text("골라 주세요")]]
        await chat.ask(f"{name} 해 줘")
        assert NO_WORKING_DOCUMENT in _results(chat.requests[-1])[-1]
    _changed_once(chat, 0)
    assert await _proposal(chat) is None


async def _proposal(chat: ClaudeChat) -> object:
    place = f"/api/conversations/{chat.id}/working-document"
    document = (await chat.client.get(place)).json()["document"]
    return document and document["proposal"]


@pytest.mark.parametrize("said", [NO_WORKING_DOCUMENT, NOT_ALONE, CONTINUED_RUN])
def test_what_a_refused_call_says_names_nobody(said: str) -> None:
    assert not detect(said, list(PACKS))


@pytest.mark.parametrize("other", ["upload", "document"])
async def test_a_document_that_was_not_chosen_alone(chat: ClaudeChat, other: str) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n임차료는 삼백만 원입니다\n")
    more: dict[str, Any] = {}
    chosen = await _choose(chat, note)
    if other == "upload":
        more["attachmentIds"] = [await _upload(chat, "plan.txt", "계획서")]
    else:
        page = await _document(chat, PAGE, "<p>참고</p>")
        chosen["resourceContext"]["resources"].append(_named(page))
    for name, args in CALLS.items():
        call = tool_use(name, args, f"toolu_{name}")
        chat.wire.script = [[THINKING, call], [THINKING, text("하나만 골라 주세요")]]
        await chat.ask(f"{name} 해 줘", **chosen, **more)
        assert NOT_ALONE in _results(chat.requests[-1])[-1]
    assert await _proposal(chat) is None


@pytest.mark.parametrize("way", ["approval", "regenerate"])
async def test_a_run_that_goes_on_or_answers_again_changes_no_document(
    chat: ClaudeChat, way: str
) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n임차료는 삼백만 원입니다\n")
    await chat.ask_before("current_datetime")
    edit = tool_use("propose_document_edit", EDIT, "toolu_edit")
    if way == "approval":
        time = tool_use("current_datetime", {}, "toolu_time")
        chat.wire.script = [[THINKING, time, edit], [THINKING, text("다시 보내 주세요")]]
        run = await chat.ask("초안을 최종으로 바꿔 줘", **await _choose(chat, note))
        assert run.status == "interrupted"
        await chat.resume({"type": "approve"})
    else:
        chat.wire.script = [[THINKING, text("무엇을 바꿀까요?")]]
        await chat.ask("초안을 최종으로 바꿔 줘", **await _choose(chat, note))
        chat.wire.script = [[THINKING, edit], [THINKING, text("다시 보내 주세요")]]
        await chat.regenerate("초안을 최종으로 바꿔 줘")
    assert CONTINUED_RUN in _results(chat.requests[-1])[-1]
    assert await _proposal(chat) is None

    chat.wire.script = [[THINKING, edit], [THINKING, text("제안했습니다")]]
    await chat.ask("초안을 최종으로 바꿔 줘", **await _choose(chat, note))
    assert "Draft staged for user review" in _results(chat.requests[-1])[-1]


async def test_the_tools_stay_after_an_approval(chat: ClaudeChat) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n임차료는 삼백만 원입니다\n")
    await chat.ask("안녕")
    chosen = len(chat.requests)
    await chat.ask_before("current_datetime")
    assert (await chat.ask("읽어 줘", **await _choose(chat, note))).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"
    await chat.ask_before()
    await chat.ask("고마워", **await _choose(chat, note))
    await chat.ask("이어서 해 줘")
    _changed_once(chat, chosen)


async def test_the_tools_stay_when_another_worker_takes_the_run_over(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n")
    await chat.ask("안녕")
    lost = await chat.ask("읽어 줘", **await _choose(chat, note))
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, lost.id)
        run.status, run.is_active, run.owner_token = "running", True, uuid.uuid4()
        run.recovery_runtime_digest = "1" * 64
        run.metadata_json = {**(run.metadata_json or {}), ATTACHMENT_LOADER: 1}
        run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
        await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(recovery, "start_conversation_run", start)
    monkeypatch.setattr(recovery, "recovery_pin_matches", lambda *_: True)
    monkeypatch.setattr(recovery, "resolve_recovery_checkpoint", AsyncMock(return_value="saved"))
    await recovery.recover_stale_chat_runs(
        session_factory=TestSession,
        company_session=lambda _scope: TestSession(),
        registry=RunTaskRegistry(worker_instance_id="replacement"),
        stale_before=utc_now_naive() - timedelta(minutes=1),
        run_id=lost.id,
    )
    assert start.await_args is not None
    inputs = start.await_args.kwargs["cfg"].attachment_inputs
    assert inputs.working_tools == WORKING
    documents = DocumentTools(inputs)
    documents.number(await chat.stored())
    for tool in documents.working_tools():
        assert await tool.ainvoke(CALLS[tool.name]) == CONTINUED_RUN


async def test_a_branch_that_named_no_document_has_no_such_tools(chat: ClaudeChat) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n")
    await chat.ask("안녕")
    before = len(chat.requests)
    await chat.ask("읽어 줘", **await _choose(chat, note))
    assert _defined(chat.requests[before]) == WORKING
    again = len(chat.requests)
    await chat.edit("읽어 줘", "문서 없이 답해 줘")
    await chat.ask("고마워")
    assert all(not _defined(request) for request in chat.requests[again:])
    assert not rewritten([*chat.requests[:before], *chat.requests[again:]])


async def test_a_chat_that_only_reads_documents_has_no_such_tools(chat: ClaudeChat) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n임차료는 삼백만 원입니다\n")
    file = await _upload(chat, "plan.txt", "계획서")
    await chat.ask("읽어 줘", resourceContext={"resources": [_named(note)]})
    await chat.ask("이것도 읽어 줘", attachmentIds=[file])
    await chat.ask("고마워")
    assert "임차료" in _whole(chat.requests[-1]) and "계획서" in _whole(chat.requests[-1])
    assert not rewritten(chat.requests)
    assert all(not _defined(request) for request in chat.requests)
    async with TestSession() as db:
        context = unit_context(TEST_USER_ID)
        assert not await named_working_document(db, conversation_id=chat.id, context=context)


async def test_a_run_that_nobody_watches_has_no_such_tools(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n")
    file = await _upload(chat, "plan.txt", "계획서")
    await chat.ask("읽어 줘", **await _choose(chat, note))
    assert _defined(chat.requests[-1]) == WORKING
    monkeypatch.setattr(runtime_agent_preparation, "_unwatched", lambda *_, **__: True)
    await chat.ask("계획서도 읽어 줘", attachmentIds=[file])
    assert "read_document" in str(chat.requests[-1]["tools"])
    assert not _defined(chat.requests[-1])


async def test_editing_that_was_turned_off_takes_the_tools_away(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = await _document(chat, MARKDOWN, "# 초안\n")
    await chat.ask("읽어 줘", **await _choose(chat, note))
    assert _defined(chat.requests[-1]) == WORKING
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    await chat.ask("고마워")
    assert not _defined(chat.requests[-1])


@pytest.mark.parametrize(
    ("engines", "names"),
    [
        ((), {"propose_document_edit"}),
        (("md",), {"propose_document_edit", "propose_word_conversion"}),
        (("xlsx",), {"propose_document_edit", "propose_document_conversion"}),
        (("md", "docx", "hwp"), WORKING),
    ],
)
def test_the_settings_alone_decide_which_tools_there_are(
    monkeypatch: pytest.MonkeyPatch, engines: tuple[str, ...], names: set[str]
) -> None:
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(document_engine, "enabled", lambda target: target in engines)
    assert agent_edits.tool_names() == names
    monkeypatch.setattr(settings, "artifact_revisions", False)
    assert not agent_edits.tool_names()
