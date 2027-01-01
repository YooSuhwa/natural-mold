"""A chat with helpers goes on after what its agent found in other chats was changed or deleted."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.chat_recovery.fence import withdrawn_by
from app.config import settings
from app.exceptions import AppError
from app.feature_settings import CHAT_PAST_CONVERSATIONS
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.team import Split, Team
from app.services.execution_contract.identity import digest
from tests.anthropic_wire import THINKING, tool_use
from tests.claude_chat import ClaudeChat
from tests.claude_requests import misfit_thinking, rewritten, spoken
from tests.conftest import TestSession
from tests.test_conversation_reference import _artifact
from tests.test_request_prefix_shared_files import _next_chat
from tests.test_team_in_chats import REPORT, TeamChat, _says
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team
from tests.test_team_withdrawn_in_chats import (
    SUMS_UP,
    _a_helper_works_alone,
    _ask,
    _starts_alike,
    _stops,
    _told,
)
from tests.test_team_withdrawn_on_screen import _open

pytestmark = pytest.mark.parametrize("team", ["shared"], indirect=True)
"""Only these runs look into other chats."""

TITLE, FILE = "예산 회의", "budget.html"
FOUND = "예산 자료를 찾았습니다."
"""The answer that rests on what was found."""


@dataclass
class Past:
    chat: ClaudeChat
    file: UUID


@pytest.fixture
async def past(team: TeamChat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Past:
    """Another chat with a file, after the chat read a report of a helper."""
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    monkeypatch.setattr("app.conversation_reference.tools.async_session", TestSession)
    other = await _next_chat(team.chat)
    other.wire.script = [_says("회의 답")]
    await other.ask("회의 정리해 줘")
    file = await _artifact(other.id, team.chat.agent_id, tmp_path, FILE)
    await _edit(Conversation, other.id, title=TITLE)
    team.told(_says(SUMS_UP))
    assert (await team.chat.ask("시장 조사")).status == "completed"
    return Past(other, file)


async def _edit(model: type[Any], key: UUID, **values: Any) -> None:
    async with TestSession() as db:
        row = await db.get_one(model, key)
        for name, value in values.items():
            setattr(row, name, value)
        await db.commit()


def _looks(past: Past, *, file: bool) -> list[dict[str, Any]]:
    if file:
        return [
            THINKING,
            tool_use("read_artifact", {"artifact_id": str(past.file)}, "toolu_find"),
        ]
    return [THINKING, tool_use("search_conversations", {"query": "예산"}, "toolu_find")]


async def _finds(chat: ClaudeChat, past: Past, *, file: bool) -> None:
    chat.wire.script = [_looks(past, file=file), _says(FOUND)]
    assert (await chat.ask("예산 찾아 줘")).status == "completed"
    assert (f"<h1>{FILE}" if file else TITLE) in str(chat.requests[-1])


async def _goes_on(past: Past) -> None:
    past.chat.wire.script = [_says("더 답함")]
    await past.chat.ask("더 말해 줘")


async def _is_renamed(past: Past) -> None:
    await _edit(Conversation, past.chat.id, title="다른 이름")
    await _edit(ConversationArtifact, past.file, display_name="other.html")


async def _is_deleted(past: Past) -> None:
    answer = await past.chat.client.delete(f"/api/conversations/{past.chat.id}")
    assert answer.status_code == 204, answer.text


async def _is_off(_: Past) -> None:
    async with TestSession() as db:
        for company in await db.scalars(select(Tenant)):
            company.settings = {"features": {CHAT_PAST_CONVERSATIONS: False}}
        await db.commit()


async def _file_is_deleted(past: Past) -> None:
    await _edit(ConversationArtifact, past.file, status="deleted")


@pytest.mark.parametrize("file", [False, True])
@pytest.mark.parametrize("change", [_goes_on, _is_renamed])
async def test_what_was_found_stays_when_the_other_chat_goes_on_or_is_renamed(
    team: TeamChat, past: Past, change: Callable[[Past], Awaitable[None]], file: bool
) -> None:
    chat = team.chat
    await _finds(chat, past, file=file)
    await change(past)
    first = len(team.asked)
    await _ask(chat, "하나", "둘")

    later = team.asked[first:]
    assert _told(later, REPORT) == _told(later, f"<h1>{FILE}" if file else TITLE) == [0, 1]
    assert _starts_alike(later) and not rewritten(later) and not misfit_thinking(chat.requests)
    assert FOUND in (await _open(chat)).said("assistant")


@pytest.mark.parametrize(
    ("change", "file"),
    [
        (_is_deleted, False),
        (_is_deleted, True),
        (_is_off, False),
        (_file_is_deleted, True),
    ],
)
async def test_the_chat_goes_on_without_what_may_not_be_read_any_more(
    team: TeamChat, past: Past, change: Callable[[Past], Awaitable[None]], file: bool
) -> None:
    """The report that was read before stays."""
    chat = team.chat
    await _finds(chat, past, file=file)
    await change(past)
    first, asked = len(team.asked), ["시장 조사", "예산 찾아 줘"]
    for question in ("하나", "둘"):
        screen = await _open(chat)
        assert screen.said("user") == asked and SUMS_UP in screen.said("assistant")
        assert not [words for words in (TITLE, FOUND, f"<h1>{FILE}") if words in screen.text]
        await _ask(chat, question)
        asked.append(question)

    later = team.asked[first:]
    assert not _told(later, TITLE, FOUND, f"<h1>{FILE}")
    assert _told(later, REPORT) == _told(later, SUMS_UP) == [0, 1]
    assert spoken(later[0])[-2:] == [("user", "예산 찾아 줘"), ("user", "하나")]
    assert _starts_alike(later) and not rewritten(later) and not misfit_thinking(chat.requests)


@pytest.mark.parametrize("file", [False, True])
@pytest.mark.parametrize("at_once", [False, True])
async def test_a_helper_works_without_the_team_after_the_chat_looked_into_others(
    team: TeamChat, past: Past, file: bool, at_once: bool
) -> None:
    chat, hidden = team.chat, (TITLE, f"<h1>{FILE}", FOUND)
    if at_once:
        looks = _looks(past, file=file)
        await _a_helper_works_alone(team, "예산을 더 찾아 줘", looks, hidden=hidden)
    else:
        await _finds(chat, past, file=file)
    await _a_helper_works_alone(team, "더 찾아 줘", hidden=hidden)
    await _ask(chat, "하나")
    assert (f"<h1>{FILE}" if file else TITLE) in str(chat.requests[-1])
    assert all(one["tools"] == team.asked[0]["tools"] for one in team.asked)
    assert not misfit_thinking(chat.requests)


async def test_a_split_is_refused_after_the_chat_looked_into_others(
    team: TeamChat, past: Past
) -> None:
    chat = team.chat
    await _finds(chat, past, file=False)
    work = {"subagent_type": team.helper, "description": "자료를 찾아 줘"}
    chat.wire.script = [[THINKING, tool_use("start_team_task", work, "toolu_start")], _says("끝")]
    assert (await chat.ask("나눠서 찾아 줘")).status == "completed"
    assert "team_unavailable" in str(chat.requests[-1]["messages"][-1])
    async with TestSession() as db:
        assert not await db.scalar(select(Split.id))


async def _was_kept_by_an_older_version(chat: ClaudeChat, past: Past) -> None:
    """The file was kept together with its names and its chat."""
    async with TestSession() as db:
        file = await db.get_one(ConversationArtifact, past.file)
        version = await db.get_one(ArtifactVersion, file.current_version_id)
        other = await db.get_one(Conversation, past.chat.id)
        seen = digest([other.active_branch_checkpoint_id, str(other.updated_at), other.title])
        names = [file.display_name, file.logical_path, version.original_filename]
        kept = [str(other.id), seen, str(version.id), version.sha256, *names, version.object_key]
        changed = 0
        for run in await db.scalars(select(ConversationRun).filter_by(conversation_id=chat.id)):
            sources = dict((run.metadata_json or {}).get("team_sources_v1", {}))
            if f"file/{past.file}" in sources:
                sources[f"file/{past.file}"] = digest(kept)
                run.metadata_json = {**(run.metadata_json or {}), "team_sources_v1": sources}
                changed += 1
        assert changed == 1
        await db.commit()


@pytest.mark.parametrize("helped", [True, False])
@pytest.mark.parametrize("same", [True, False])
async def test_a_file_that_was_read_before_an_update_stays_while_nothing_changed(
    team: TeamChat, past: Past, tmp_path: Path, same: bool, helped: bool
) -> None:
    chat = team.chat if helped else await _next_chat(team.chat)
    await _finds(chat, past, file=True)
    await _was_kept_by_an_older_version(chat, past)
    if not same:
        async with TestSession() as db:
            file = await db.get_one(ConversationArtifact, past.file)
            version = await db.get_one(ArtifactVersion, file.current_version_id)
            (tmp_path / "objects" / version.object_key).write_bytes(b"new")
            file.sha256 = version.sha256 = hashlib.sha256(b"new").hexdigest()
            await db.commit()
    first = len(chat.requests)
    await _ask(chat, "하나", "둘")

    later = chat.requests[first:]
    assert _told(later, f"<h1>{FILE}") == _told(later, FOUND) == ([0, 1] if same else [])
    assert (FOUND in (await _open(chat)).said("assistant")) is same
    assert not rewritten(later) and not misfit_thinking(chat.requests)


async def test_a_chat_without_a_team_goes_on_too(team: TeamChat, past: Past) -> None:
    chat = await _next_chat(team.chat)
    await _ask(chat, "처음")
    await _finds(chat, past, file=False)
    await _is_deleted(past)
    screen = await _open(chat)
    assert screen.said("user") == ["처음", "예산 찾아 줘"]
    assert screen.said("assistant") == ["처음 답"]
    assert not [words for words in (TITLE, FOUND) if words in screen.text]
    await _ask(chat, "하나")
    assert (await _open(chat)).said("assistant") == ["처음 답", "하나 답"]
    async with TestSession() as db:
        assert not await db.scalar(select(Team.id).where(Team.conversation_id == chat.id))


async def test_only_the_run_stops_while_the_right_to_look_cannot_be_checked(
    team: TeamChat, past: Past, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    await _finds(chat, past, file=False)
    first = len(team.asked)

    async def silent(*_args: Any) -> None:
        raise AppError(code="authz_unavailable", message="잠시 후", status=503)

    with monkeypatch.context() as patch:
        patch.setattr("app.conversation_reference.queries.require_agent_run", silent)
        await _stops(chat, chat.ask("하나"), "authority_unavailable", shown="STALE_POLICY")
        answer = await chat.client.get(f"/api/conversations/{chat.id}/ag-ui/snapshot")
        assert answer.status_code == 503 and TITLE not in answer.text
    await _ask(chat, "둘")

    later = team.asked[first:]
    assert _told(later, TITLE) == _told(later, REPORT) == list(range(len(later)))
    assert not any(withdrawn_by(run.metadata_json) for run in await chat.runs())
