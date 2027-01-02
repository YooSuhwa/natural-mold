"""A file tool that finds nothing tells the model so, and the chat goes on."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.agent_runtime import runtime_filesystem_secure_backend
from app.models.conversation_run import ConversationRun
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_chat import ClaudeChat
from tests.claude_requests import Request
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_request_prefix_chats import COST, SALES, _changed_from, _use_prepared_runs
from tests.test_request_prefix_chats import chat as chat

on_both_paths = pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])
MISSING = ("no file or folder", "not found", "path_not_found")


def _results(request: Request) -> dict[str, str]:
    """What the model reads behind each call of a file tool."""
    return {
        block["tool_use_id"]: str(block["content"])
        for message in request["messages"]
        for block in message["content"]
        if isinstance(block, dict) and block["type"] == "tool_result"
    }


def _calls(**calls: tuple[str, dict[str, Any]]) -> list[list[dict[str, Any]]]:
    return [[THINKING, tool_use(name, args, call)] for call, (name, args) in calls.items()]


@on_both_paths
async def test_the_model_reads_that_nothing_is_there(chat: ClaudeChat, prepared: bool) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    own = f"/conversations/{chat.id}"
    chat.wire.script = [
        *_calls(
            own_folder=("ls", {"path": own}),
            file=("read_file", {"file_path": f"{own}/report.md"}),
            folder=("ls", {"path": f"{own}/drafts"}),
            search=("grep", {"pattern": "매출", "path": f"{own}/drafts"}),
            names=("glob", {"pattern": "*.md", "path": f"{own}/drafts"}),
        ),
        [THINKING, text("아직 만든 파일이 없습니다.")],
    ]
    run = await chat.ask(SALES)
    assert run.status == "completed", run.error_code
    assert (await chat.ask(COST)).status == "completed"

    _changed_from(chat)
    read = _results(chat.requests[-1])
    assert any(one in read["file"] for one in MISSING), read["file"]
    assert not any("denied" in read[call] for call in ("own_folder", "folder", "search", "names"))
    assert {one.llm_path == "lease" for one in await chat.runs()} == {prepared}


async def _approved(chat: ClaudeChat) -> ConversationRun:
    run = await chat.ask(SALES)
    while run.status == "interrupted":
        run = await chat.resume({"type": "approve"})
    return run


async def test_an_edit_that_does_not_fit_says_why(chat: ClaudeChat) -> None:
    own = f"/conversations/{chat.id}"
    path = f"{own}/report.md"

    def edit(old: str, file: str = path) -> tuple[str, dict[str, Any]]:
        return "edit_file", {"file_path": file, "old_string": old, "new_string": "손실"}

    chat.wire.script = [
        *_calls(
            written=("write_file", {"file_path": path, "content": "매출 3건"}),
            absent=edit("이익"),
            newline=edit("매출 3건\n"),
            empty=edit(""),
            no_file=edit("이익", f"{own}/draft.md"),
            no_folder=edit("이익", f"{own}/drafts/draft.md"),
            behind=("read_file", {"file_path": path, "offset": 50}),
        ),
        [THINKING, text("보고서에 그 말이 없습니다.")],
    ]
    run = await _approved(chat)
    assert run.status == "completed", run.error_code

    read = _results(chat.requests[-1])
    assert "String not found in file: '이익'" in read["absent"]
    assert "does not end with a newline" in read["newline"]
    assert "cannot be empty" in read["empty"]
    assert MISSING[0] in read["no_file"] and MISSING[0] in read["no_folder"]
    assert "exceeds file length" in read["behind"]


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
async def test_an_edit_that_may_have_been_saved_ends_the_answer(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, error: type[OSError]
) -> None:
    path = f"/conversations/{chat.id}/report.md"
    save = runtime_filesystem_secure_backend.atomic_replace_private

    def saved_then_failed(*args: Any) -> None:
        save(*args)
        if args[-1]:
            raise error

    monkeypatch.setattr(
        runtime_filesystem_secure_backend, "atomic_replace_private", saved_then_failed
    )
    edit = {"file_path": path, "old_string": "매출", "new_string": "손실"}
    chat.wire.script = [
        *_calls(
            written=("write_file", {"file_path": path, "content": "매출 3건"}),
            edited=("edit_file", edit),
        ),
        [THINKING, text("고쳤습니다.")],
    ]
    with pytest.raises(AssertionError, match="recovery_effect_unconfirmed"):
        await _approved(chat)


async def test_a_file_that_is_no_text_does_not_end_the_answer(
    chat: ClaudeChat, tmp_path: Path
) -> None:
    folder = tmp_path / "data" / "conversations" / str(chat.id)
    folder.mkdir(parents=True)
    (folder / "scan.dat").write_bytes(b"\xff\xfe\x00")
    path = f"/conversations/{chat.id}/scan.dat"
    chat.wire.script = [
        *_calls(scan=("read_file", {"file_path": path})),
        [THINKING, text("글로 읽을 수 없는 파일입니다.")],
    ]
    run = await chat.ask(SALES)
    assert run.status == "completed", run.error_code
    assert str(tmp_path) not in _results(chat.requests[-1])["scan"]
