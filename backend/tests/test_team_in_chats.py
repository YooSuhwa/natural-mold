"""What a helper told the agent of a web chat stays where that agent first read it."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from sqlalchemy import select, update

from app.agent_runtime import (
    private_chat_summarization,
    runtime_agent_builder,
    summarization_defaults,
)
from app.config import settings
from app.models.agent import Agent
from app.models.model import Model
from app.models.organization import Organization
from app.models.team import Message, Task
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from app.team.settings import TeamPolicy, save_policy
from tests import anthropic_wire
from tests.anthropic_wire import THINKING, text, tool_use
from tests.authz.unit_scope_fixture import unit_context
from tests.claude_chat import Answer, ChatWire, ClaudeChat, _approval, summarize_at
from tests.claude_requests import Request, misfit_thinking, texts
from tests.conftest import TEST_USER_ID, TestSession
from tests.feature_setting_helpers import enable_child_instructions
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_request_prefix_chats import _use_prepared_runs
from tests.test_request_prefix_chats import chat as chat
from tests.test_request_prefix_chats import completed_local_run as completed_local_run

REPORT = "지역별 매출 보고"
REFUSED = "답하지 않겠습니다."
TELLS, WAITS = "동료에게 알려 줘", "동료의 보고를 기다려 줘"


@dataclass
class TeamChat:
    chat: ClaudeChat
    helper: str

    def told(self, *answers: Answer, kind: str = "report") -> None:
        """The next question goes to the helper, which writes to the agent before it answers."""
        work = {"subagent_type": self.helper, "description": "자료를 찾아 줘"}
        first = len(self.chat.requests)
        self.chat.wire.script = [
            [THINKING, tool_use("task", work, f"toolu_task{first}")],
            [THINKING, tool_use("list_teammates", {}, f"toolu_list{first}")],
        ]

        async def write() -> None:
            async with TestSession() as db:
                root = select(Task).where(Task.mode == "root").order_by(Task.created_at.desc())
                to = str((await db.scalars(root)).first().id)  # type: ignore[union-attr]
            sent = {"to": to, "kind": kind, "text": REPORT}
            self.chat.wire.script += [
                [THINKING, tool_use("send_team_message", sent, f"toolu_send{first}")],
                [THINKING, text("찾았습니다.")],
                *answers,
            ]

        self.chat.wire.meanwhile[first + 1] = write

    @property
    def asked(self) -> list[Request]:
        """The requests of the chat's own agent. What writes a summary has no instructions."""
        asked = [one for one in self.chat.requests if "system" in one]
        return [one for one in asked if "자료를 찾는 도우미" not in str(one["system"])]

    def times(self) -> list[int]:
        """How often each of those requests carries the report."""
        return [sum(REPORT in said for said in texts(request)) for request in self.asked]

    async def states(self) -> list[str]:
        async with TestSession() as db:
            return list(await db.scalars(select(Message.state).order_by(Message.sequence)))


def _says(words: str) -> Any:
    return [THINKING, text(words)]


def _refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude ends the answer that says ``REFUSED`` as one that it refused to give."""
    events = anthropic_wire._events

    def ended(message: Any, blocks: Answer, reason: str) -> list[dict[str, Any]]:
        refused = any(block.get("text") == REFUSED for block in blocks)
        return events(message, blocks, "refusal" if refused else reason)

    monkeypatch.setattr(anthropic_wire, "_events", ended)


def _helpers_talk(monkeypatch: pytest.MonkeyPatch) -> None:
    """One helper reports to the other, which then uses a tool that needs an approval."""
    answer, usual, told = ChatWire.__call__, ChatWire._usual, asyncio.Event()

    async def waits(wire: ChatWire, request: httpx2.Request) -> httpx2.Response:
        sent = json.loads(request.content)
        if WAITS in "".join(texts(sent)):
            async with asyncio.timeout(30):
                await told.wait()
        return await answer(wire, request)

    def says(wire: ChatWire, request: httpx2.Request, number: int) -> Answer:
        sent = json.loads(request.content)
        said, everything = "".join(texts(sent)), str(sent["messages"])
        looks = [THINKING, tool_use("list_teammates", {}, f"toolu_{number}")]
        if WAITS in said:
            if "now_iso" in everything:
                return _says("받았습니다.")
            asks = [THINKING, tool_use("current_datetime", {}, f"toolu_{number}")]
            return asks if REPORT in said else looks
        if TELLS in said:
            if "message_id" in everything:
                told.set()
                return _says("알렸습니다.")
            if not (peer := re.search(r'"id": "([0-9a-f-]{36})", "name": "자료 조사', everything)):
                return looks
            report = {"to": peer[1], "kind": "report", "text": REPORT}
            return [THINKING, tool_use("send_team_message", report, f"toolu_{number}")]
        return usual(wire, request, number)

    monkeypatch.setattr(ChatWire, "__call__", waits)
    monkeypatch.setattr(ChatWire, "_usual", says)


@pytest.fixture(params=["shared", "prepared"])
async def team(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> TeamChat:
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100"))
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    enable_child_instructions(monkeypatch, True)
    helper = await chat.add_helper()
    async with TestSession() as db:
        price = Decimal("0.000001")
        await db.execute(
            update(Model).values(
                max_output_tokens=1000, cost_per_input_token=price, cost_per_output_token=price
            )
        )
        for agent in (await db.scalars(select(Agent))).all():
            org = await db.get_one(Organization, agent.org_id)
            org.settings = {"features": {"agents.team_parent": True, "agents.team_peer": True}}
            await db.flush()
            allowed = TeamPolicy(revision=0, team_parent=True, team_peer=True)
            await save_policy(db, unit_context(TEST_USER_ID), agent.id, allowed)
        await db.commit()
    if request.param == "prepared":
        await _use_prepared_runs(chat)
    return TeamChat(chat, helper)


@pytest.mark.parametrize("how", ["regenerate", "edit"])
async def test_a_report_stays_in_its_place_when_a_later_answer_is_made_again(
    team: TeamChat, how: str
) -> None:
    chat = team.chat
    team.told(_says("정리했습니다."))
    await chat.ask("시장 조사")
    chat.wire.script = [_says("요약입니다."), _says("새 요약입니다."), _says("셋입니다.")]
    await chat.ask("요약해 줘")
    if how == "regenerate":
        await chat.regenerate("요약해 줘")
    else:
        await chat.edit("요약해 줘", "표로 바꿔 줘")
    await chat.ask("다음 질문")

    assert team.times() == [0, 1, 1, 1, 1]
    first, _, *later = map(texts, team.asked[1:])
    assert all(said[: len(first)] == first for said in later)
    assert not misfit_thinking(chat.requests)


@pytest.mark.parametrize("team", ["prepared"], indirect=True)
@pytest.mark.parametrize("on_detection", ["redact", "block"])
async def test_a_report_stays_in_a_chat_that_may_not_keep_the_original_text(
    team: TeamChat, on_detection: DetectionAction
) -> None:
    chat = team.chat
    async with TestSession() as db:
        rules = ConversationGateConfig(
            web_mode="enforce", prohibit_original=True, on_detection=on_detection
        )
        await _publish_policy(db, rules)
    team.told(_says("정리했습니다."))
    runs = [await chat.ask("시장 조사")]
    chat.wire.script = [_says("요약입니다."), _says("새 요약입니다."), _says("셋입니다.")]
    runs.append(await chat.ask("요약해 줘"))
    runs.append(await chat.regenerate("요약해 줘"))
    runs.append(await chat.ask("다음 질문"))

    assert [run.status for run in runs] == ["completed"] * 4 and runs[0].llm_path == "lease"
    assert await team.states() == ["consumed"] and team.times() == [0, 1, 1, 1, 1]
    assert not misfit_thinking(chat.requests)


async def test_a_report_of_an_answer_that_was_replaced_is_gone(team: TeamChat) -> None:
    chat = team.chat
    team.told(_says("정리했습니다."))
    await chat.ask("시장 조사")
    chat.wire.script = [_says("다시 정리했습니다."), _says("둘입니다.")]
    await chat.regenerate("시장 조사")
    await chat.ask("다음 질문")

    assert team.times() == [0, 1, 0, 0]
    assert not misfit_thinking(chat.requests)


@pytest.mark.parametrize(
    ("when", "decision"),
    [("at once", "approve"), ("after another step", "approve"), ("at once", "reject")],
)
async def test_a_report_stays_when_the_run_goes_on_after_an_approval(
    team: TeamChat, when: str, decision: str
) -> None:
    chat = team.chat
    await chat.ask_before("current_datetime")
    asks = [THINKING, tool_use("current_datetime", {}, "toolu_when")]
    counts = [THINKING, tool_use("list_teammates", {}, "toolu_who")]
    team.told(*([asks] if when == "at once" else [counts, asks]))
    waiting = await chat.ask("시장 조사")
    assert waiting.status == "interrupted" and await team.states() == ["consumed"]
    chat.wire.script = [_says("정리했습니다."), _says("요약입니다.")]
    await chat.resume({"type": decision})
    await chat.ask("요약해 줘")

    assert team.times() == [0] + [1] * (len(team.asked) - 1)
    first, *later = map(texts, team.asked[1:])
    assert all(said[: len(first)] == first for said in later)
    assert not misfit_thinking(chat.requests)


@pytest.mark.parametrize("team", ["prepared"], indirect=True)
async def test_a_helper_keeps_what_another_told_it_when_it_goes_on_after_an_approval(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    async with TestSession() as db:
        asks = [_approval(["current_datetime"])]
        await db.execute(
            update(Agent).where(Agent.id != chat.agent_id).values(middleware_configs=asks)
        )
        await db.commit()
    _helpers_talk(monkeypatch)
    work = [{"subagent_type": team.helper, "description": words} for words in (TELLS, WAITS)]
    tasks = [tool_use("task", one, f"toolu_task{at}") for at, one in enumerate(work)]
    chat.wire.script = [[THINKING, *tasks]]
    assert (await chat.ask("시장 조사")).status == "interrupted"
    assert await team.states() == ["consumed"]
    assert (await chat.resume({"type": "approve"})).status == "completed"

    told = [said for said in map(texts, chat.requests) if WAITS in "".join(said)]
    before, after = told[-2:]
    assert REPORT in "".join(before) and after[: len(before)] == before
    assert not misfit_thinking(chat.requests)


async def test_a_question_that_the_model_refused_is_left_out_with_the_report(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    _refuses(monkeypatch)
    team.told([text(REFUSED)])
    await chat.ask("시장 조사")
    chat.wire.script = [_says("둘입니다."), _says("셋입니다.")]
    await chat.ask("다른 질문")
    await chat.ask("다음 질문")

    assert team.times() == [0, 1, 0, 0]
    assert not any("시장 조사" in said for request in team.asked[2:] for said in texts(request))


async def test_a_question_refused_after_the_report_was_read_is_left_out(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    _refuses(monkeypatch)
    team.told([THINKING, tool_use("list_teammates", {}, "toolu_who")], [text(REFUSED)])
    await chat.ask("시장 조사")
    chat.wire.script = [_says("둘입니다.")]
    await chat.ask("다른 질문")

    assert team.times() == [0, 1, 1, 0]
    assert not any("시장 조사" in said for said in texts(team.asked[-1]))


async def test_a_report_stays_when_the_model_refuses_a_later_question(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    _refuses(monkeypatch)
    team.told(_says("정리했습니다."))
    await chat.ask("시장 조사")
    chat.wire.script = [[text(REFUSED)], _says("셋입니다.")]
    await chat.ask("다른 질문")
    await chat.ask("다음 질문")

    assert team.times() == [0, 1, 1, 1]
    assert not misfit_thinking(chat.requests)


async def test_the_chat_goes_on_after_the_request_with_a_report_failed(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    answer = ChatWire.__call__

    async def broken(wire: ChatWire, request: httpx2.Request) -> httpx2.Response:
        answered = await answer(wire, request)
        if wire.answers[-1] != [text("고장")]:
            return answered
        error = {"type": "invalid_request_error", "message": "broken"}
        return httpx2.Response(400, json={"type": "error", "error": error})

    monkeypatch.setattr(ChatWire, "__call__", broken)
    team.told([text("고장")])
    with pytest.raises(AssertionError, match="provider_invalid_request"):
        await chat.ask("시장 조사")
    chat.wire.script = [_says("둘입니다.")]
    await chat.ask("다른 질문")

    assert team.times() == [0, 1, 0]
    assert await team.states() == ["review"]


@pytest.mark.parametrize("why", ["its sender has finished", "the budget is used up"])
async def test_the_tools_stay_when_a_message_cannot_be_delivered(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    chat = team.chat
    waits_for_reply = why == "its sender has finished"
    team.told(_says("정리했습니다."), kind="question" if waits_for_reply else "report")
    write = chat.wire.meanwhile[1]

    async def told() -> None:
        await write()
        if not waits_for_reply:
            monkeypatch.setattr(settings, "team_messaging_budget", Decimal("0.0001"))

    chat.wire.meanwhile[1] = told
    await chat.ask("시장 조사")
    chat.wire.script = [_says("요약입니다.")]
    await chat.ask("요약해 줘")

    assert team.times() == [0, 0, 0]
    first, *later = ([tool["name"] for tool in request["tools"]] for request in team.asked)
    assert "reply_team_message" in first and all(tools == first for tools in later)
    assert not misfit_thinking(chat.requests)


async def test_the_last_report_stays_after_the_turns_that_read_them_were_summarized(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = team.chat
    summarize_at(monkeypatch, 8, keep=3)
    limits = runtime_agent_builder.compute_summarization_defaults
    for module in (summarization_defaults, private_chat_summarization):
        monkeypatch.setattr(module, "compute_summarization_defaults", limits)
    for answer, question in (("첫 정리입니다.", "시장 조사"), ("둘째 정리입니다.", "더 조사")):
        team.told(_says(answer))
        await chat.ask(question)
    for question in ("하나", "둘", "셋"):
        await chat.ask(question)

    asked = [texts(request) for request in team.asked]
    assert team.times() == [0, 1, 1, 2, 2, 2, 1, 1, 1, 1]
    last = asked[3][-1]
    for before, after in (asked[4:6], asked[6:8], asked[8:]):
        assert before[0].startswith("Here is a summary") and last in before[1:3]
        assert after[: len(before)] == before
    assert not misfit_thinking(chat.requests)
