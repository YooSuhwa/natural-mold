"""The person opens a chat and goes on with it when they may no longer read what its team said."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select

from app.conversation_gate.decisions import GateReason, GateRejected
from app.exceptions import NotFoundError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.schemas.chat_resource_context import ChatResourceContextRequest, ChatResourceReference
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from app.services.ag_ui_read_branch import accepts_fork_handoff
from app.services.chat_resource_context import ChatResourceContextResolver
from app.services.chat_resource_context_errors import ResourceContextNotFoundError
from app.services.chat_resource_context_sources import ResourceContextScope
from tests.anthropic_wire import THINKING, text, tool_use
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import unit_context
from tests.claude_chat import ClaudeChat
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_request_prefix_shared_files import _next_chat, _someone_else
from tests.test_team_in_chats import REPORT, TeamChat, _says
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team
from tests.test_team_withdrawn_in_chats import (
    SUMS_UP,
    _ask,
    _organization,
    _summarize,
    _switch,
    _told,
    prepared,
)
from tests.test_team_withdrawn_in_chats import plain_ids as plain_ids

RESTS = "보고대로라면 늘었습니다."
"""A later answer, which rests on the one that read the report."""
WITHHELD = (REPORT, SUMS_UP, RESTS, "찾았습니다.")


@dataclass
class Screen:
    """What the page of a chat loads when it is opened."""

    snapshot: dict[str, Any]
    text: str

    def said(self, role: str) -> list[str]:
        rows = self.snapshot["messages"]
        return [row["content"] for row in rows if row["role"] == role and row.get("content")]

    @property
    def tells(self) -> list[str]:
        return [words for words in WITHHELD if words in self.text]


async def _open(chat: ClaudeChat) -> Screen:
    base = f"/api/conversations/{chat.id}"
    paths = ["", "/ag-ui/snapshot?display=true", "/ag-ui/history-page", "/messages"]
    paths += ["/pinned-summary", "/child-tasks", "/independent-jobs", "/run-inputs", "/steers"]
    paths += ["/goal", "/message-origins", "/debug/traces", "/artifacts", "/files", "/feedback"]
    answers = {}
    for path in paths:
        answers[path] = await chat.client.get(base + path)
        assert answers[path].status_code == 200, (path, answers[path].text)
    text = "".join(answer.text for answer in answers.values())
    for run in await chat.runs():
        for path in (f"/runs/{run.id}", f"/debug/traces/{run.id}"):
            text += (await chat.client.get(base + path)).text
        text += (await chat.client.get(f"{base}/ag-ui/events?physicalRunId={run.id}")).text
    snapshot = answers["/ag-ui/snapshot?display=true"].json()
    page = answers["/ag-ui/history-page"].json()["history"]
    assert [row["id"] for row in page["messages"]] == [row["id"] for row in snapshot["messages"]]
    return Screen(snapshot, text)


async def _reports(team: TeamChat) -> None:
    await _ask(team.chat, "처음")
    team.told(_says(SUMS_UP))
    assert (await team.chat.ask("시장 조사")).status == "completed"
    team.chat.wire.script = [_says(RESTS)]
    await team.chat.ask("요약해 줘")


@pytest.mark.parametrize(("change", "returns"), [(_switch, False), (_organization, True)])
async def test_the_chat_opens_and_goes_on_while_the_report_may_not_be_read(
    team: TeamChat, change: Callable[[bool], Awaitable[None]], returns: bool
) -> None:
    """What was said before an agent lost the right stays out of reach of that agent."""
    chat, asked = team.chat, ["처음", "시장 조사", "요약해 줘"]
    await _reports(team)
    before = await _open(chat)
    assert len(before.tells) == len(WITHHELD) and before.said("user") == asked
    await change(False)
    first = len(team.asked)
    answers = ["처음 답"]
    for question in ("하나", "둘"):
        screen = await _open(chat)
        assert screen.said("user") == asked and screen.said("assistant") == answers
        assert not screen.tells
        await _ask(chat, question)
        asked.append(question)
        answers.append(f"{question} 답")
    await change(True)
    screen = await _open(chat)
    assert screen.said("user") == asked
    assert len(screen.tells) == (len(WITHHELD) if returns else 0)
    await _ask(chat, "셋")
    assert (await _open(chat)).said("user") == [*asked, "셋"]
    assert not _told(team.asked[first:], *WITHHELD[:3])


@prepared
async def test_a_summarized_chat_opens(team: TeamChat, monkeypatch: pytest.MonkeyPatch) -> None:
    chat = team.chat
    _summarize(monkeypatch)
    await _reports(team)
    chat.wire.script = [_says("물든 요약입니다."), _says("셋 답")]
    await chat.ask("셋")
    await _switch(False)
    screen = await _open(chat)
    asked = ["처음", "시장 조사", "요약해 줘", "셋"]
    assert screen.said("user") == asked and screen.said("assistant") == ["처음 답"]
    assert not screen.tells and "물든 요약" not in screen.text
    chat.wire.script = [_says("깨끗한 요약입니다."), _says("넷 답")]
    assert (await chat.ask("넷")).status == "completed"
    screen = await _open(chat)
    assert screen.said("user") == [*asked, "넷"] and not screen.tells


@prepared
@pytest.mark.parametrize("on_detection", ["redact", "block"])
async def test_a_chat_that_may_not_keep_the_original_text_opens(
    team: TeamChat, plain_ids: None, on_detection: DetectionAction
) -> None:
    chat = team.chat
    async with TestSession() as db:
        rules = ConversationGateConfig(
            web_mode="enforce", prohibit_original=True, on_detection=on_detection
        )
        await _publish_policy(db, rules)
    await _reports(team)
    await _switch(False)
    screen = await _open(chat)
    asked = ["처음", "시장 조사", "요약해 줘"]
    assert screen.said("user") == asked and screen.said("assistant") == ["처음 답"]
    assert not screen.tells
    await _ask(chat, "하나")
    screen = await _open(chat)
    assert screen.said("user") == [*asked, "하나"]
    assert screen.said("assistant") == ["처음 답", "하나 답"] and not screen.tells
    await _switch(True)
    assert (await _open(chat)).said("user") == [*asked, "하나"]
    await _ask(chat, "둘")


@prepared
async def test_another_answer_is_chosen(team: TeamChat) -> None:
    """The one that may not be shown can be chosen too, and says nothing."""
    chat = team.chat
    await _ask(chat, "처음")
    team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    told = (await chat._checkpoints())[0][0]
    await _switch(False)
    chat.wire.script = [_says("다른 답")]
    assert (await chat.edit("시장 조사", "매출 조사")).status == "completed"
    clean = (await chat._checkpoints())[0][0]
    switch = f"/api/conversations/{chat.id}/messages/switch-branch"
    for branch, *said in ((told, "시장 조사"), (clean, "매출 조사", "다른 답")):
        chosen = await chat.client.post(switch, json={"checkpoint_id": branch})
        assert chosen.status_code == 204, chosen.text
        screen = await _open(chat)
        assert screen.said("user") == ["처음", said[0]]
        assert screen.said("assistant") == ["처음 답", *said[1:]] and not screen.tells
        await _ask(chat, f"{said[0]} 다음")
        assert (await _open(chat)).said("assistant") == ["처음 답", *said[1:], f"{said[0]} 다음 답"]


def _id_of(screen: Screen, words: str) -> str:
    return next(row["id"] for row in screen.snapshot["messages"] if row.get("content") == words)


@prepared
async def test_only_what_is_shown_can_be_pinned_and_quoted(team: TeamChat) -> None:
    chat = team.chat
    await _reports(team)
    before = await _open(chat)
    clean, told = _id_of(before, "처음 답"), _id_of(before, SUMS_UP)
    path = f"/api/conversations/{chat.id}/pinned-summary"
    assert (await chat.client.put(path, json={"message_id": told})).status_code == 200
    await _switch(False)
    assert (await chat.client.get(path)).json() == {"summary": None}
    refused = await chat.client.put(path, json={"message_id": told})
    assert refused.status_code == 422 and SUMS_UP not in refused.text
    pinned = await chat.client.put(path, json={"message_id": clean})
    assert pinned.status_code == 200, pinned.text
    assert (await chat.client.get(path)).json()["summary"]["snapshot_text"] == "처음 답"
    rating = {"conversation_id": str(chat.id), "rating": "up"}
    rated = await chat.client.post(f"/api/messages/{clean}/feedback", json=rating)
    assert rated.status_code == 200, rated.text

    other = await _next_chat(chat)
    for scope, message, found in ((chat, clean, True), (chat, told, False), (other, clean, False)):
        assert await _quotes(scope, chat, message) == found


async def _quotes(here: ClaudeChat, chat: ClaudeChat, message: str) -> bool:
    """Whether a question asked ``here`` can quote a ``message`` of ``chat``."""
    quote = ChatResourceReference(kind="conversation", id=chat.id, message_id=message, quote="답")
    scope = ResourceContextScope(unit_context(TEST_USER_ID), chat.agent_id, here.id)
    async with TestSession() as db:
        try:
            await ChatResourceContextResolver(db, scope).resolve(
                ChatResourceContextRequest(resources=[quote])
            )
        except (NotFoundError, ResourceContextNotFoundError):
            return False
    return True


@prepared
async def test_the_chat_opens_when_the_answer_that_read_the_report_waits(team: TeamChat) -> None:
    chat = team.chat
    await chat.ask_before("current_datetime")
    await _ask(chat, "처음")
    when = tool_use("current_datetime", {}, "toolu_when")
    team.told([THINKING, text(SUMS_UP), when])
    assert (await chat.ask("시장 조사")).status == "interrupted"
    await _switch(False)
    screen = await _open(chat)
    assert screen.said("user") == ["처음", "시장 조사"] and screen.said("assistant") == ["처음 답"]
    assert not screen.snapshot["interrupts"] and not screen.tells
    await _ask(chat, "하나")
    screen = await _open(chat)
    assert screen.said("assistant") == ["처음 답", "하나 답"] and not screen.tells
    async with TestSession() as db:
        assert list(await db.scalars(select(ApprovalRequest.status))) == ["canceled"]


@prepared
async def test_a_question_waits_for_an_approval_that_is_shown(team: TeamChat) -> None:
    chat = team.chat
    await _reports(team)
    await _switch(False)
    await chat.ask_before("current_datetime")
    chat.wire.script = [[THINKING, tool_use("current_datetime", {}, "toolu_when")]]
    assert (await chat.ask("하나")).status == "interrupted"
    body = ag_ui_run_input(chat.id, messages=[{"id": "q", "role": "user", "content": "둘"}])
    refused = await chat.client.post(f"/api/conversations/{chat.id}/ag-ui/runs", json=body)
    assert refused.status_code == 409, refused.text
    assert len((await _open(chat)).snapshot["interrupts"]) == 1


@prepared
async def test_a_later_answer_is_approved_made_again_and_edited(team: TeamChat) -> None:
    chat = team.chat
    await chat.ask_before("current_datetime")
    await _reports(team)
    await _switch(False)
    chat.wire.script = [[THINKING, tool_use("current_datetime", {}, "toolu_when")]]
    assert (await chat.ask("하나")).status == "interrupted"
    screen = await _open(chat)
    asked = ["처음", "시장 조사", "요약해 줘"]
    assert screen.said("user") == [*asked, "하나"] and len(screen.snapshot["interrupts"]) == 1
    chat.wire.script = [_says("하나 답")]
    assert (await chat.resume({"type": "approve"})).status == "completed"
    screen = await _open(chat)
    assert screen.said("assistant") == ["처음 답", "하나 답"] and not screen.snapshot["interrupts"]
    chat.wire.script = [_says("하나 새 답")]
    remade = await chat.regenerate("하나")
    assert remade.status == "completed"
    async with TestSession() as db:
        here = await db.get_one(Conversation, chat.id)
        assert await accepts_fork_handoff(db, here, unit_context(TEST_USER_ID), remade)
    screen = await _open(chat)
    assert screen.said("assistant") == ["처음 답", "하나 새 답"] and not screen.tells
    chat.wire.script = [_says("표입니다.")]
    assert (await chat.edit("요약해 줘", "표로")).status == "completed"
    screen = await _open(chat)
    assert screen.said("user") == ["처음", "시장 조사", "표로"]
    assert screen.said("assistant") == ["처음 답", "표입니다."] and not screen.tells


@prepared
async def test_the_work_of_an_answer_is_shown_with_it(team: TeamChat) -> None:
    chat = team.chat
    path = f"/api/conversations/{chat.id}/child-tasks"
    await _reports(team)
    (told,) = (await chat.client.get(path)).json()["items"]
    assert told["result"] == "찾았습니다."
    assert (await chat.client.get(f"{path}/{told['id']}/wait")).status_code == 200
    await _switch(False)
    work = {"subagent_type": team.helper, "description": "다른 자료를 찾아 줘"}
    chat.wire.script = [
        [THINKING, tool_use("task", work, "toolu_later")],
        _says("새로 찾았습니다."),
        _says("하나 답"),
    ]
    await chat.ask("하나")
    (later,) = (await chat.client.get(path)).json()["items"]
    assert later["result"] == "새로 찾았습니다."
    for task, *found in ((told, 404, 404), (later, 200, 409)):
        waits = await chat.client.get(f"{path}/{task['id']}/wait")
        stopped = await chat.client.post(f"{path}/{task['id']}/cancel")
        assert [waits.status_code, stopped.status_code] == found


@prepared
async def test_nothing_is_kept_or_shown_while_the_rights_are_not_known(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    await _reports(team)

    async def kept() -> list[Any]:
        return [run.metadata_json for run in await chat.runs()]

    before = await kept()

    async def silent(*_args: Any, **_kwargs: Any) -> str:
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)

    paths = ("ag-ui/snapshot?display=true", "ag-ui/history-page", "messages", "child-tasks")
    with monkeypatch.context() as patch:
        patch.setattr("app.team.access.inspect_text", silent)
        for path in paths:
            answer = await chat.client.get(f"/api/conversations/{chat.id}/{path}")
            assert answer.status_code == 503, (path, answer.text)
            assert not [words for words in WITHHELD if words in answer.text]
    assert len((await _open(chat)).tells) == len(WITHHELD)
    await _switch(False)
    assert not (await _open(chat)).tells
    assert await kept() == before


@prepared
async def test_nobody_else_reads_a_chat_with_a_team(team: TeamChat) -> None:
    chat = team.chat
    await _reports(team)
    await _switch(False)
    await _ask(chat, "하나")
    base = f"/api/conversations/{chat.id}"
    assert (await chat.client.get(f"{base}/messages?view=export")).status_code == 404
    assert (await chat.client.post(f"{base}/share")).status_code == 404

    other = await _next_chat(chat)
    looks = [THINKING, tool_use("read_conversation", {"conversation_id": str(chat.id)}, "toolu_r")]
    other.wire.script = [looks, _says("다른 답")]
    first = len(chat.requests)
    await other.ask("그 대화를 읽어 줘")
    read = str(chat.requests[first:])
    assert "toolu_r" in read and not [words for words in (*WITHHELD, "하나 답") if words in read]

    async with TestSession() as db:
        chat_row = await db.get_one(Conversation, chat.id)
        chat_row.user_id = await _someone_else()
        await db.commit()
    for path in ("", "/ag-ui/snapshot?display=true", "/ag-ui/history-page", "/messages"):
        assert (await chat.client.get(base + path)).status_code == 404
