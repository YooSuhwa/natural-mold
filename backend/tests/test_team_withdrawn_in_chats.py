"""A web chat goes on when its agent may no longer be told what its team said."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any
from uuid import UUID, uuid5

import pytest
from sqlalchemy import func, select, update

from app.agent_runtime import (
    private_chat_summarization,
    runtime_agent_builder,
    summarization_defaults,
)
from app.authz.denials import authz_unavailable
from app.chat_recovery.fence import withdrawn_by
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.credentials import tester
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.emergency_stop import EmergencyStop
from app.models.message_attachment import MessageAttachment
from app.models.organization import Organization, Tenant
from app.models.team import Message, Task
from app.models.tool import AgentToolLink, Tool
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from app.services import chat_resource_context_sources
from app.services.tenants.versioning import bump_timestamp
from app.team import messages
from app.team.contract import new_reference
from app.team.settings import TeamPolicy, read_policy, save_policy
from tests.anthropic_wire import THINKING, tool_use
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.claude_chat import Answer, ClaudeChat, summarize_at
from tests.claude_requests import Request, misfit_thinking, rewritten, spoken, texts
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_request_prefix_files import _upload
from tests.test_request_prefix_shared_files import _from_other_chats, _next_chat, _remove
from tests.test_team_in_chats import REPORT, TELLS, WAITS, TeamChat, _helpers_talk, _says
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team

SUMS_UP = "보고를 정리했습니다."
"""The answer that read the report, so it may tell what the report said."""

prepared = pytest.mark.parametrize("team", ["prepared"], indirect=True)


async def _switch(on: bool, *, peer: bool | None = None) -> None:
    owner = unit_context(TEST_USER_ID)
    async with TestSession() as db:
        for agent in await db.scalars(select(Agent.id)):
            revision = (await read_policy(db, owner, agent)).revision
            policy = TeamPolicy(
                revision=revision, team_parent=on, team_peer=on if peer is None else peer
            )
            await save_policy(db, owner, agent, policy)
        await db.commit()


async def _organization(on: bool) -> None:
    async with TestSession() as db:
        for org in await db.scalars(select(Organization)):
            org.settings = {"features": {"agents.team_parent": on, "agents.team_peer": on}}
        await db.commit()


async def _ask(chat: ClaudeChat, *questions: str) -> None:
    for question in questions:
        chat.wire.script = [_says(f"{question} 답")]
        assert (await chat.ask(question)).status == "completed"


async def _stops(chat: ClaudeChat, run: Awaitable[Any], code: str, *, shown: str) -> None:
    """The run ends with ``code``. The page is told ``shown``, which has it read the chat again."""
    with pytest.raises(AssertionError, match=shown):
        await run
    with pytest.raises(AssertionError, match=code):
        await chat.last_run()


async def _reads_a_file(team: TeamChat) -> str:
    """The chat reads a report, and then a file of another chat."""
    other = await _next_chat(team.chat)
    file = await _upload(other, "plan.txt", "계획서 내용")
    other.wire.script = [_says("봤습니다.")]
    await other.ask("이거 봐", attachmentIds=[file])
    team.told(_says(SUMS_UP))
    await team.chat.ask("시장 조사")
    team.chat.wire.script = [_says("파일 답")]
    await team.chat.ask("파일 봐", **_from_other_chats(file))
    return file


async def _a_helper_works_alone(
    team: TeamChat, question: str, *before: Answer, hidden: tuple[str, ...]
) -> None:
    """It is asked after ``before`` and may not write to the team. It is only told its task."""
    chat = team.chat
    counts = [select(func.count()).select_from(model) for model in (Task, Message)]
    async with TestSession() as db:
        known = [await db.scalar(count) for count in counts]
    first = len(chat.requests)
    work = {"subagent_type": team.helper, "description": "자료를 더 찾아 줘"}
    sent = {"to": str(new_reference()), "kind": "report", "text": REPORT}
    chat.wire.script = [
        *before,
        [THINKING, tool_use("task", work, f"toolu_task{first}")],
        [THINKING, tool_use("list_teammates", {}, f"toolu_list{first}")],
        [THINKING, tool_use("send_team_message", sent, f"toolu_send{first}")],
        _says("더 찾았습니다."),
        _says("더 정리했습니다."),
    ]
    assert (await chat.ask(question)).status == "completed"
    helper = [one for one in chat.requests[first:] if one not in team.asked]
    assert len(helper) == 3 and texts(helper[0])[-1].endswith("자료를 더 찾아 줘")
    assert str(helper[-1]).count("team_unavailable") == 2 and not _told(helper, *hidden)
    assert "더 찾았습니다." in str(team.asked[-1]["messages"])
    async with TestSession() as db:
        assert [await db.scalar(count) for count in counts] == known


def _told(requests: list[Request], *words: str) -> list[int]:
    return [n for n, one in enumerate(requests) if any(word in str(one) for word in words)]


def _starts_alike(requests: list[Request]) -> bool:
    said = [[words for _, words in spoken(request)] for request in requests]
    return all(after[: len(before)] == before for before, after in pairwise(said))


@pytest.fixture
def plain_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ids of team messages without digits that a protected chat takes for a number."""

    def reference() -> UUID:
        while re.search("[0-9]-|[0-9]{5}", str(uuid5(found := new_reference(), "team.input"))):
            pass
        return found

    monkeypatch.setattr(messages, "new_reference", reference)


@pytest.mark.parametrize(
    ("change", "guarded"), [(_switch, True), (_switch, False), (_organization, True)]
)
async def test_the_chat_goes_on_after_the_team_was_turned_off_and_on_again(
    team: TeamChat,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[bool], Awaitable[None]],
    guarded: bool,
) -> None:
    chat = team.chat
    if not guarded:
        monkeypatch.setattr(settings, "guardrail_default_template", "")
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    await change(False)
    await _ask(chat, "하나", "둘")
    await change(True)
    await _ask(chat, "셋", "넷")

    later = team.asked[2:]
    assert not _told(later, REPORT, SUMS_UP)
    assert all("찾았습니다." in str(request["messages"]) for request in later)
    answered = [("user", "하나"), ("assistant", "하나 답"), ("user", "둘"), ("assistant", "둘 답")]
    answered += [("user", "셋"), ("assistant", "셋 답"), ("user", "넷")]
    assert spoken(later[-1]) == [("user", "시장 조사"), *answered]
    assert _starts_alike(later)
    assert not rewritten(later[:2]) and not rewritten(later[2:])
    assert not misfit_thinking(chat.requests)


@pytest.mark.parametrize("read", [True, False])
async def test_the_chat_goes_on_after_a_file_of_another_chat_was_deleted(
    team: TeamChat, read: bool
) -> None:
    chat = team.chat
    other = await _next_chat(chat)
    file = await _upload(other, "plan.txt", "계획서 내용")
    other.wire.script = [_says("봤습니다.")]
    await other.ask("이거 봐", attachmentIds=[file])
    team.told(_says(SUMS_UP))
    if not read:
        chat.wire.meanwhile[len(chat.requests) + 3] = lambda: _switch(False)
    await chat.ask("시장 조사")
    assert await team.states() == ["consumed" if read else "history"]
    chat.wire.script = [_says("파일 답")]
    await chat.ask("파일 봐", **_from_other_chats(file))
    first = len(team.asked)
    await _remove(file)
    await _ask(chat, "하나", "둘", "셋")

    later = team.asked[first:]
    assert not _told(later, REPORT, "계획서 내용")
    assert _told(later, SUMS_UP) == ([] if read else [0, 1, 2])
    assert not rewritten(later) and not misfit_thinking(chat.requests)


@pytest.mark.parametrize("gone", [False, True])
async def test_a_helper_works_without_the_team_after_a_file_of_another_chat_was_read(
    team: TeamChat, gone: bool
) -> None:
    chat, file = team.chat, await _reads_a_file(team)
    if gone:
        await _remove(file)
    for question in ("더 찾아 줘", "한 번 더 찾아 줘"):
        await _a_helper_works_alone(team, question, hidden=("계획서 내용", "파일 답", "파일 봐"))
    await _ask(chat, "하나")
    assert not misfit_thinking(chat.requests)


@prepared
async def test_a_file_of_another_chat_stays_when_it_was_only_renamed(team: TeamChat) -> None:
    chat, file = team.chat, await _reads_a_file(team)
    first = len(team.asked)
    async with TestSession() as db:
        (await db.get_one(MessageAttachment, UUID(file))).filename = "계획.txt"
        await db.commit()
    await _ask(chat, "하나", "둘")

    later = team.asked[first:]
    assert _told(later, REPORT) == _told(later, "계획서 내용") == [0, 1]
    assert _starts_alike(later) and not misfit_thinking(chat.requests)


@prepared
@pytest.mark.parametrize("where", ["_sha256_path", "run_in_threadpool"])
async def test_only_the_run_stops_while_the_files_do_not_answer(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    chat, _ = team.chat, await _reads_a_file(team)
    first = len(team.asked)

    def broken(*_args: Any) -> str:
        raise OSError("storage is down")

    with monkeypatch.context() as patch:
        patch.setattr(chat_resource_context_sources, where, broken)
        await _stops(chat, chat.ask("하나"), "authority_unavailable", shown="STALE_POLICY")
    await _ask(chat, "둘")

    later = team.asked[first:]
    assert _told(later, REPORT) == _told(later, "계획서 내용") == list(range(len(later)))
    assert not any(withdrawn_by(run.metadata_json) for run in await chat.runs())


@prepared
@pytest.mark.parametrize("changed", ["limit", "first rules", "stricter rules"])
async def test_a_report_that_the_rules_of_now_let_through_stays(
    team: TeamChat, plain_ids: None, changed: str
) -> None:
    chat = team.chat
    if changed == "stricter rules":
        await chat.protect("redact")
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    if changed == "limit":
        async with TestSession() as db:
            for company in await db.scalars(select(Tenant)):
                company.limits = {**(company.limits or {}), "monthly_spend_limit": "1000"}
                company.updated_at = bump_timestamp(company.updated_at)
            await db.commit()
    else:
        await chat.protect("block" if changed == "stricter rules" else "redact")
    await _ask(chat, "하나", "둘")

    later = team.asked[2:]
    assert _told(later, REPORT) == _told(later, SUMS_UP) == [0, 1]
    assert _starts_alike(later) and not misfit_thinking(chat.requests)


async def _helper_key(team: TeamChat) -> str:
    """The path of a key that only the helper uses."""
    async with TestSession() as db:
        made = CredentialCreation("anthropic", "도우미 키", {"api_key": "sk-ant-helper"})
        key = await create_test_credential(db, made, unit_context(TEST_USER_ID))
        await db.execute(
            update(Agent).where(Agent.id != team.chat.agent_id).values(llm_credential_id=key.id)
        )
        await db.commit()
        return f"/api/credentials/{key.id}"


async def _patch_key(chat: ClaudeChat, key: str, **values: Any) -> None:
    tag = (await chat.client.get(key)).headers["etag"]
    changed = await chat.client.patch(key, json=values, headers={"If-Match": tag})
    assert changed.status_code == 200, changed.text


@pytest.mark.parametrize("changed", ["tested", "renamed", "renewed", "signed out"])
async def test_a_report_stays_when_the_key_of_its_sender_was_only_changed(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    chat, key = team.chat, await _helper_key(team)
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    if changed == "tested":

        async def works(*_args: Any) -> tester.TestResult:
            return tester.TestResult(True, 200, "ok", {})

        monkeypatch.setattr("app.routers.credentials.CredentialTester.run", works)
        assert (await chat.client.post(f"{key}/test")).status_code == 200
    elif changed == "signed out":
        async with TestSession() as db:
            (await db.get_one(Credential, UUID(key[-36:]))).status = "auth_needed"
            await db.commit()
    else:
        new = {"name": "새 이름"} if changed == "renamed" else {"data": {"api_key": "sk-ant-new"}}
        await _patch_key(chat, key, **new)
    await _ask(chat, "하나", "둘")

    later = team.asked[2:]
    assert _told(later, REPORT) == _told(later, SUMS_UP) == [0, 1]
    assert _starts_alike(later) and not misfit_thinking(chat.requests)


@pytest.mark.parametrize("taken", ["disabled", "deleted"])
async def test_a_report_is_left_out_when_the_key_of_its_sender_was_taken_away(
    team: TeamChat, taken: str
) -> None:
    chat, key = team.chat, await _helper_key(team)
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    if taken == "disabled":
        await _patch_key(chat, key, status="disabled")
    else:
        async with TestSession() as db:
            away = update(Agent).where(Agent.id != chat.agent_id).values(llm_credential_id=None)
            await db.execute(away)
            await db.commit()
        tag = (await chat.client.get(key)).headers["etag"]
        gone = await chat.client.delete(key, headers={"If-Match": tag})
        assert gone.status_code == 204, gone.text
    await _ask(chat, "하나", "둘")
    assert not _told(team.asked[2:], REPORT, SUMS_UP)


@prepared
@pytest.mark.parametrize("whose", ["helper", "main"])
@pytest.mark.parametrize("changed", ["described", "detached", "switched off"])
async def test_a_report_stays_when_a_tool_was_only_changed(
    team: TeamChat, whose: str, changed: str
) -> None:
    chat = team.chat
    async with TestSession() as db:
        main = await db.get_one(Agent, chat.agent_id)
        helper = await db.scalar(select(Agent.id).where(Agent.id != main.id))
        tool = Tool(
            org_id=main.org_id,
            tenant_id=main.tenant_id,
            user_id=main.user_id,
            definition_key="builtin:calculator",
            name="계산기",
            parameters={},
        )
        db.add(tool)
        await db.flush()
        link = AgentToolLink(agent_id=main.id if whose == "main" else helper, tool_id=tool.id)
        db.add(link)
        await db.commit()
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    assert await team.states() == ["consumed"]
    async with TestSession() as db:
        tool, link = await db.merge(tool), await db.merge(link)
        if changed == "detached":
            await db.delete(link)
        elif changed == "described":
            tool.description = "두 수를 계산합니다."
        else:
            tool.enabled = False
        await db.commit()
    await _ask(chat, "하나", "둘")

    later = team.asked[2:]
    stays = [] if changed == "switched off" else [0, 1]
    assert _told(later, REPORT) == _told(later, SUMS_UP) == stays
    assert _starts_alike(later) and not misfit_thinking(chat.requests)


async def test_a_report_is_back_after_its_sender_was_stopped_for_a_while(team: TeamChat) -> None:
    chat = team.chat
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    async with TestSession() as db:
        helper = (await db.scalars(select(Agent).where(Agent.id != chat.agent_id))).one()
        stop = EmergencyStop(
            tenant_id=helper.tenant_id,
            scope_type="agent",
            scope_id=helper.id,
            reason="점검",
            stopped_at=datetime.now(UTC),
        )
        db.add(stop)
        await db.commit()
    await _ask(chat, "하나")
    async with TestSession() as db:
        await db.delete(await db.merge(stop))
        await db.commit()
    await _ask(chat, "둘")
    assert _told(team.asked[2:], REPORT) == [0, 1]


async def test_only_the_run_stops_while_the_right_to_the_helper_cannot_be_asked(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"

    async def silent(*_args: Any) -> None:
        raise authz_unavailable()

    with monkeypatch.context() as patch:
        patch.setattr("app.authz.child_task_authorization._require_delegation", silent)
        await _stops(chat, chat.ask("하나"), "authority_unavailable", shown="STALE_POLICY")
    await _ask(chat, "둘")
    later = team.asked[2:]
    assert _told(later, REPORT) == list(range(len(later)))
    assert not any(withdrawn_by(run.metadata_json) for run in await chat.runs())


@prepared
@pytest.mark.parametrize("now", ["redact", "block"])
async def test_the_chat_goes_on_without_a_report_that_the_rules_of_now_change_or_refuse(
    team: TeamChat, plain_ids: None, monkeypatch: pytest.MonkeyPatch, now: DetectionAction
) -> None:
    chat, report = team.chat, "담당자 번호는 010-1234-5678입니다."
    monkeypatch.setattr("tests.test_team_in_chats.REPORT", report)
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    assert _told(team.asked, report) == [1]
    await chat.protect(now)
    await _ask(chat, "하나", "둘")

    later = team.asked[2:]
    assert not _told(later, "담당자", "010-1234-5678", SUMS_UP)
    assert not rewritten(later) and not misfit_thinking(chat.requests)


@prepared
async def test_only_the_run_stops_while_the_rules_do_not_answer(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"

    async def silent(*_args: Any, **_kwargs: Any) -> str:
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)

    with monkeypatch.context() as patch:
        patch.setattr("app.team.access.inspect_text", silent)
        await _stops(chat, chat.ask("하나"), "authority_unavailable", shown="DETECTOR_UNAVAIL")
    await _ask(chat, "둘")

    later = team.asked[2:]
    assert _told(later, REPORT) == _told(later, SUMS_UP) == list(range(len(later)))
    assert not any(withdrawn_by(run.metadata_json) for run in await chat.runs())


@prepared
async def test_a_report_is_checked_once_in_a_run(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_asked(*_args: Any) -> dict[UUID, UUID | None]:
        return {}

    monkeypatch.setattr("app.services.returned_turns.unshown", not_asked)
    chat = team.chat
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    checked: list[str] = []

    async def inspect(policy: Any, text: str, **kwargs: Any) -> str:
        checked.append(text)
        return await inspect_text(policy, text, **kwargs)

    monkeypatch.setattr("app.team.access.inspect_text", inspect)
    look = [[THINKING, tool_use("current_datetime", {}, f"toolu_look{n}")] for n in range(3)]
    chat.wire.script = [*look, _says("하나 답")]
    assert (await chat.ask("하나")).status == "completed"
    assert _told(team.asked[2:], REPORT) == [0, 1, 2, 3] and checked.count(REPORT) == 1


@prepared
@pytest.mark.parametrize("on_detection", ["redact", "block"])
async def test_a_chat_that_may_not_keep_the_original_text_goes_on(
    team: TeamChat, plain_ids: None, on_detection: DetectionAction
) -> None:
    chat = team.chat
    async with TestSession() as db:
        rules = ConversationGateConfig(
            web_mode="enforce", prohibit_original=True, on_detection=on_detection
        )
        await _publish_policy(db, rules)
    team.told(_says(SUMS_UP))
    assert (await chat.ask("시장 조사")).status == "completed"
    await _switch(False)
    await _ask(chat, "하나", "둘")
    await _switch(True)
    await _ask(chat, "셋", "넷")

    later = team.asked[2:]
    assert not _told(later, REPORT, SUMS_UP)
    assert _starts_alike(later)
    assert not rewritten(later[:2]) and not rewritten(later[2:])
    assert not misfit_thinking(chat.requests)


async def test_an_answer_that_was_made_again_from_one_that_read_the_report_is_left_out(
    team: TeamChat,
) -> None:
    """One that replaced an answer from before the report stays."""
    chat = team.chat
    await _ask(chat, "처음")
    team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    for made in ("다시 만든 답", "또 만든 답"):
        chat.wire.script = [_says(made)]
        await chat.regenerate("시장 조사")
    assert _told(team.asked[3:], SUMS_UP) == [0] and _told(team.asked[3:], "다시 만든 답") == [1]
    await _switch(False)
    first = len(team.asked)
    await _ask(chat, "하나")
    chat.wire.script = [_says("새 처음 답")]
    await chat.regenerate("처음")
    await _ask(chat, "둘")

    later = team.asked[first:]
    assert not _told(later, REPORT, SUMS_UP, "다시 만든 답", "또 만든 답")
    assert spoken(later[0]) == [
        ("user", "처음"),
        ("assistant", "처음 답"),
        ("user", "시장 조사"),
        ("user", "하나"),
    ]
    assert spoken(later[-1]) == [("user", "처음"), ("assistant", "새 처음 답"), ("user", "둘")]
    assert not misfit_thinking(chat.requests)


async def test_an_answer_that_was_made_again_before_the_report_stays(team: TeamChat) -> None:
    chat = team.chat
    await _ask(chat, "처음")
    team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    chat.wire.script = [_says("새 처음 답")]
    await chat.regenerate("처음")
    await _switch(False)
    await _ask(chat, "하나")
    said = [words for _, words in spoken(team.asked[-1])]
    assert said == ["처음", "새 처음 답", "하나"]


@prepared
@pytest.mark.parametrize("settled", [False, True])
async def test_a_later_answer_is_made_again_without_the_report(
    team: TeamChat, settled: bool
) -> None:
    """At once, or when another question already left the report out."""
    chat = team.chat
    await chat.ask_before("current_datetime")
    team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    chat.wire.script = [_says("보고대로라면 늘었습니다.")]
    await chat.ask("요약해 줘")
    await _switch(False)
    if settled:
        await _ask(chat, "잠깐")
    first = len(team.asked)
    chat.wire.script = [_says("새 요약입니다.")]
    assert (await chat.regenerate("요약해 줘")).status == "completed"
    await _ask(chat, "하나")
    chat.wire.script = [[THINKING, tool_use("current_datetime", {}, "toolu_when")]]
    assert (await chat.regenerate("하나")).status == "interrupted"
    chat.wire.script = [_says("하나 새 답")]
    assert (await chat.resume({"type": "approve"})).status == "completed"
    chat.wire.script = [_says("둘 답")]
    assert (await chat.edit("하나", "둘")).status == "completed"

    later = team.asked[first:]
    assert not _told(later, REPORT, SUMS_UP, "보고대로라면")
    assert "바로 아래 질문의 답을 다시" in str(later[0]["messages"])
    assert "이전 답변" not in str(later[0]["messages"])
    assert "이전 답변과 다른" in str(later[2]["messages"])
    assert "하나 답" in str(later[2]["messages"])
    assert [words for _, words in spoken(later[-1])] == [
        "시장 조사",
        "요약해 줘",
        "새 요약입니다.",
        "둘",
    ]
    assert not misfit_thinking(chat.requests)


async def test_an_approval_that_waited_when_the_team_was_turned_off_ends_only_its_run(
    team: TeamChat,
) -> None:
    chat = team.chat
    await chat.ask_before("current_datetime")
    team.told([THINKING, tool_use("current_datetime", {}, "toolu_when")])
    assert (await chat.ask("시장 조사")).status == "interrupted"
    await _switch(False)
    approval = chat.resume({"type": "approve"})
    await _stops(chat, approval, "authority_revoked", shown="SNAPSHOT_REQUIRED")
    await _ask(chat, "하나", "둘")

    assert team.times() == [0, 1, 0, 0]
    assert not _told(team.asked[2:], "toolu_when")
    assert not misfit_thinking(chat.requests)


async def test_an_approval_of_a_later_question_is_shown_and_answered(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    await chat.ask_before("current_datetime")
    team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    await _switch(False)
    post, shown = chat.post, []

    async def kept(**body: object) -> object:
        shown.append(await post(**body))
        return shown[-1]

    monkeypatch.setattr(chat, "post", kept)
    chat.wire.script = [[THINKING, tool_use("current_datetime", {}, "toolu_when")]]
    assert (await chat.ask("지금 몇 시야?")).status == "interrupted"
    chat.wire.script = [_says("알려 드렸습니다.")]
    assert (await chat.resume({"type": "approve"})).status == "completed"
    await _ask(chat, "하나")

    asked, resumed = (response.text for response in shown[:2])
    assert '"interrupts":[{' in asked and "TOOL_CALL_RESULT" in resumed
    later = team.asked[2:]
    assert not _told(later, REPORT, SUMS_UP)
    assert not rewritten(later) and not misfit_thinking(chat.requests)


@pytest.mark.parametrize(("step", "shown"), [(4, "authority_revoked"), (5, "SNAPSHOT_REQUIRED")])
async def test_a_run_that_reads_when_the_team_is_turned_off_stops_and_the_next_goes_on(
    team: TeamChat, step: int, shown: str
) -> None:
    chat = team.chat
    looks = [THINKING, tool_use("list_teammates", {}, "toolu_who")]
    team.told(looks, _says(SUMS_UP))

    async def turned_off() -> None:
        await _switch(False)

    chat.wire.meanwhile[step] = turned_off
    await _stops(chat, chat.ask("시장 조사"), "authority_revoked", shown=shown)
    await _ask(chat, "하나", "둘")

    later = team.asked[-2:]
    assert not _told(later, REPORT, SUMS_UP, "toolu_who")
    assert not rewritten(later) and not misfit_thinking(chat.requests)


def _summarize(monkeypatch: pytest.MonkeyPatch, at: int = 8) -> None:
    summarize_at(monkeypatch, at, keep=3)
    limits = runtime_agent_builder.compute_summarization_defaults
    for module in (summarization_defaults, private_chat_summarization):
        monkeypatch.setattr(module, "compute_summarization_defaults", limits)


@prepared
async def test_a_summary_from_before_the_report_is_still_used(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    _summarize(monkeypatch)
    await _ask(chat, "처음", "다음", "그다음")
    team.told(_says("첫 요약입니다."), _says(SUMS_UP))
    await chat.ask("시장 조사")
    await _switch(False)
    first = len(chat.requests)
    await _ask(chat, "하나", "둘")

    later = chat.requests[first:]
    assert not _told(later, REPORT, SUMS_UP)
    assert _told(later, "첫 요약입니다.") == [0, 1]
    assert not rewritten(later) and not misfit_thinking(chat.requests)


@prepared
async def test_a_summary_that_may_tell_the_report_is_written_again(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    _summarize(monkeypatch)
    team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    await _ask(chat, "하나", "둘")
    chat.wire.script = [_says("물든 요약입니다."), _says("셋 답")]
    await chat.ask("셋")
    await _switch(False)
    first = len(chat.requests)
    await _ask(chat, "넷")
    chat.wire.script = [_says("새 요약입니다."), _says("다섯 답")]
    await chat.ask("다섯")
    await _switch(True)
    await _ask(chat, "여섯")

    later = chat.requests[first:]
    assert _told(chat.requests, "물든 요약입니다.") == [first - 1]
    assert not _told(later, REPORT, SUMS_UP, "하나 답", "셋 답")
    assert [words for _, words in spoken(later[0])] == ["시장 조사", "하나", "둘", "셋", "넷"]
    assert _told(later, "새 요약입니다.") == [2, 3] and _starts_alike(later[2:])
    assert not misfit_thinking(chat.requests)


@prepared
async def test_a_summary_written_without_the_report_is_written_only_once(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    await _ask(chat, "처음")
    team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    await _ask(chat, "하나", "둘", "셋")
    await _switch(False)
    _summarize(monkeypatch, 7)
    first = len(chat.requests)
    chat.wire.script = [_says("새 요약입니다."), _says("넷 답")]
    await chat.ask("넷")
    await _ask(chat, "다섯")

    later = chat.requests[first:]
    assert len(later) == 3 and _told(later, "새 요약입니다.") == [1, 2]
    assert not _told(later, REPORT, SUMS_UP, "하나 답")
    assert _starts_alike(later[1:]) and not misfit_thinking(chat.requests)


@prepared
@pytest.mark.parametrize("peer", [False, True])
async def test_only_what_may_not_be_read_is_left_out(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, peer: bool
) -> None:
    """Helpers may no longer write to each other, but may still write to the agent."""
    chat = team.chat
    await _ask(chat, "처음")
    if peer:
        _helpers_talk(monkeypatch)
        work = [{"subagent_type": team.helper, "description": words} for words in (TELLS, WAITS)]
        tasks = [tool_use("task", one, f"toolu_task{at}") for at, one in enumerate(work)]
        chat.wire.script = [[THINKING, *tasks]]
    else:
        team.told(_says(SUMS_UP))
    await chat.ask("시장 조사")
    assert await team.states() == ["consumed"]
    await _switch(True, peer=False)
    await _ask(chat, "하나", "둘")

    later = team.asked[-2:]
    told = "받았습니다." if peer else REPORT
    assert _told(team.asked, told) == ([2] if peer else [2, 3, 4])
    assert "처음 답" in str(later[0]["messages"])
    assert not rewritten(later) and not misfit_thinking(chat.requests)


@prepared
async def test_a_new_report_is_read_until_that_is_not_allowed_either(team: TeamChat) -> None:
    chat = team.chat
    team.told(_says("첫 정리입니다."))
    await chat.ask("조사")
    await _switch(False)
    await _ask(chat, "하나")
    await _switch(True)
    team.told(_says("둘째 정리입니다."))
    await chat.ask("더 조사")
    await _ask(chat, "둘")
    assert team.times() == [0, 1, 0, 0, 1, 1]
    await _switch(False)
    await _ask(chat, "셋", "넷")

    later = team.asked[-2:]
    assert not _told(later, REPORT, "첫 정리입니다.", "둘째 정리입니다.", "둘 답")
    assert "하나 답" in str(later[0]["messages"])
    assert not rewritten(later) and not misfit_thinking(chat.requests)
