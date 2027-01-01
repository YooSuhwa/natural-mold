"""What the model reads about the built-in tools, the main chat and its helper."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from deepagents import create_deep_agent
from deepagents.middleware.filesystem import GREP_TOOL_DESCRIPTION, FilesystemPermission
from deepagents.middleware.subagents import (
    DEFAULT_GENERAL_PURPOSE_DESCRIPTION,
    DEFAULT_SUBAGENT_PROMPT,
    TASK_TOOL_DESCRIPTION,
)
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from app.agent_runtime import moldy_refused_calls
from app.agent_runtime.deepagents_private import offered_tools
from app.agent_runtime.executor import build_agent
from app.agent_runtime.moldy_platform import ReadRequest, reference_result
from app.agent_runtime.runtime import tool_texts
from app.agent_runtime.runtime.instructions import COMMON, FILES
from app.config import settings
from app.conversation_gate.policy import LOCAL_DETECTOR_PACKS
from app.guardrails.detectors import detect
from app.models.agent import Agent
from app.schemas.conversation_gate import DetectionAction
from tests.anthropic_wire import tool_use
from tests.authz.d04_support import authz as authz
from tests.claude_chat import ClaudeChat
from tests.claude_requests import Request
from tests.conftest import TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_sent_requests import SAID, Talk, protect, told
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_chats import _use_prepared_runs
from tests.test_request_prefix_chats import chat as chat
from tests.test_told_skill_paths import link_documents
from tests.test_told_skill_paths import writer as writer

WORDS = dict(
    part.strip().split("\n", 1)
    for part in (Path(__file__).parent / "fixtures/tool_texts.txt").read_text().split("=== ")
    if part.strip()
)
FORM = json.loads(WORDS.pop("ask_user 입력 형식"))
MAIN = WORDS.pop("메인 대화의 지침")
USAGE = WORDS.pop("비용 조회 결과")
OWN = "담당자가 쓴 지침입니다."
CHAT = "## 이번 대화\n- 시간대: Asia/Seoul"
HAND_OVER = tool_texts.TASK.format(available_agents=f"- general-purpose: {tool_texts.HELPER}")
everywhere = pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])
ordinary = pytest.mark.parametrize("talk", ["ordinary"], indirect=True)


def tools_of(request: Request) -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in request["tools"]}


def words_of(tool: dict[str, Any]) -> str:
    """The description of the tool and of each input that has one, in the form of the fixture."""
    fields = tool["input_schema"]["properties"].items()
    inputs = [f"- {name}: {row['description']}" for name, row in fields if "description" in row]
    return "\n".join([tool["description"], *inputs])


def system_of(request: Request) -> str:
    return "\n\n".join(block["text"] for block in request["system"])


def sent_words(request: Request) -> dict[str, str]:
    return {name: words_of(tool) for name, tool in tools_of(request).items() if name in WORDS}


async def test_the_main_chat_sends_these_words(talk: Talk) -> None:
    (request,) = await talk.post("안녕하세요")

    sent = sent_words(request)
    missing = {"write_todos"} if talk.path == "prepared" else set()
    assert sent == {name: words for name, words in WORDS.items() if name not in missing}
    assert tools_of(request)["ask_user"]["input_schema"] == FORM
    assert MAIN in system_of(request)
    assert "write_todos" not in system_of(request)


@ordinary
@pytest.mark.parametrize("on_detection", ["redact", "block"])
async def test_the_check_for_personal_data_leaves_the_words(
    talk: Talk, db: Any, on_detection: DetectionAction
) -> None:
    await protect(db, on_detection)
    (request,) = await talk.post("안녕하세요")

    assert sent_words(request) == WORDS
    assert MAIN in system_of(request)


@pytest.mark.parametrize(
    "words",
    [MAIN, USAGE, moldy_refused_calls.NO_CHILD_SCRIPT, moldy_refused_calls.UNAVAILABLE],
)
def test_no_instruction_or_result_looks_like_personal_data(words: str) -> None:
    assert detect(words, sorted(LOCAL_DETECTOR_PACKS)) == []


def test_only_a_usage_answer_says_how_to_read_the_amounts() -> None:
    usage = reference_result(ReadRequest(kind="usage"), {"usage": {"available_amount": None}})
    assert usage["how_to_read"] == USAGE
    for kind, result in [("usage", {"unavailable": True}), ("decisions", {"items": []})]:
        assert "how_to_read" not in reference_result(ReadRequest(kind=kind), result)


def test_deep_agents_still_says_what_is_replaced() -> None:
    """After an update of the package, compare its new text with ``tool_texts`` and mend that."""
    assert TASK_TOOL_DESCRIPTION.count("same capabilities as the main agent") == 1
    assert "put what it needs from them in the prompt" in tool_texts.TASK
    assert DEFAULT_GENERAL_PURPOSE_DESCRIPTION.startswith(tool_texts.HELPER)
    assert tool_texts.HELPER != DEFAULT_GENERAL_PURPOSE_DESCRIPTION
    assert len(re.findall("execute tool", GREP_TOOL_DESCRIPTION)) == 1


def _tools(*rules: FilesystemPermission, model: str = "gpt-6.1-sol") -> dict[str, Any]:
    chat_model = ChatOpenAI(model=model, api_key=SecretStr("sk-fixture"))
    graph = build_agent(chat_model, [], "표를 만듭니다.", permissions=list(rules) or None)
    return dict(offered_tools(graph))


@pytest.mark.parametrize("guarded", [False, True])
def test_no_file_tool_speaks_of_a_tool_that_nobody_has(guarded: bool) -> None:
    rules = [FilesystemPermission(operations=["write"], paths=["/skills/**"], mode="deny")]
    tools = _tools(*(rules if guarded else []))

    assert "LITERAL text pattern" in tools["grep"].description
    assert "execute tool" not in tools["grep"].description
    pattern = tools["glob"].tool_call_schema.model_json_schema()["properties"]["pattern"]
    assert pattern["description"] == tool_texts._Glob.model_fields["pattern"].description


@pytest.mark.parametrize("model", ["gpt-6", "gpt-6.1-sol"])
def test_every_model_reads_the_same_about_its_helper(model: str) -> None:
    """Deep Agents has a text of its own for some models, and a graph of its own keeps it."""

    def others() -> str:
        graph = create_deep_agent(model=ChatOpenAI(model=model, api_key=SecretStr("sk-fixture")))
        return offered_tools(graph)["task"].description

    before = others()
    assert _tools(model=model)["task"].description == HAND_OVER
    assert others() == before != HAND_OVER


async def _instruct(chat: ClaudeChat) -> None:
    async with TestSession() as db:
        agent = await db.get_one(Agent, chat.agent_id)
        agent.system_prompt = OWN
        await db.commit()


async def _hand_over(chat: ClaudeChat, name: str = "general-purpose", *then: Any) -> list[Request]:
    """The requests of the turn that gives ``name`` a task, which first calls ``then``."""
    task = {"subagent_type": name, "description": "찾아 주세요"}
    chat.wire.script = [[{**tool_use("task", task), "id": "toolu_task"}], *then, SAID, SAID]
    before = len(chat.requests)
    await chat.ask("맡겨 주세요")
    return chat.requests[before:]


@everywhere
async def test_the_helper_follows_the_rules_of_its_parent(chat: ClaudeChat, prepared: bool) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    await _instruct(chat)
    root, helper, _ = await _hand_over(chat)

    assert (await chat.last_run()).llm_path == ("lease" if prepared else "ordinary")
    said = system_of(helper)
    assert said.startswith(DEFAULT_SUBAGENT_PROMPT)
    for rules in (COMMON, FILES, CHAT):
        assert said.count(rules) == 1
    assert OWN not in said
    assert tools_of(root)["task"]["description"] == HAND_OVER
    for name in ("glob", "grep"):
        assert tools_of(helper)[name] == tools_of(root)[name]


@ordinary
@pytest.mark.parametrize("mode", ["legacy", "enforce"])
async def test_the_helper_is_told_to_run_scripts_only_where_it_can(
    writer: ClaudeChat, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "skill_policy_mode", mode)
    await _instruct(writer)
    root, helper, _ = await _hand_over(writer)

    assert tool_texts.RUN_SCRIPTS in system_of(root)
    assert (tool_texts.RUN_SCRIPTS in system_of(helper)) is (mode == "legacy")
    assert "스킬 이름을 task의 subagent_type에 넣지 않습니다." in system_of(helper)


@everywhere
async def test_a_linked_agent_has_its_own_instructions_and_the_same_rules(
    chat: ClaudeChat, prepared: bool
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    name = await chat.add_helper()
    await _instruct(chat)
    _, helper, _ = await _hand_over(chat, name)

    said = system_of(helper)
    assert said.startswith("당신은 자료를 찾는 도우미입니다.")
    for rules in (COMMON, FILES, CHAT):
        assert said.count(rules) == 1
    assert OWN not in said


@ordinary
@pytest.mark.parametrize("mode", ["legacy", "enforce"])
async def test_a_linked_agent_is_told_to_run_scripts_only_where_it_can(
    writer: ClaudeChat, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "skill_policy_mode", mode)
    name = await writer.add_helper()
    await link_documents(name)
    _, helper, _ = await _hand_over(writer, name)

    assert "## 스킬\n" in system_of(helper)
    assert (tool_texts.RUN_SCRIPTS in system_of(helper)) is (mode == "legacy")


@pytest.fixture
def before_update(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """The app as it was: other instructions and texts of the tools, no rules for the helper."""
    runtime = "app.agent_runtime"
    with monkeypatch.context() as old:
        for module in ("runtime.instructions", "prepared_run_input_builder"):
            old.setattr(f"{runtime}.{module}.run_instructions", lambda prompt, **_: prompt)
        for module in (
            "deep_agent_factory",
            "filesystem_permission_middleware",
            "prepared_child_stack",
        ):
            old.setattr(f"{runtime}.{module}.told", lambda tools: tools)
        for module in ("deep_agent_factory", "prepared_run_materializer"):
            old.setattr(f"{runtime}.{module}.rules_for_helper", lambda *_, **__: "")
        for module in ("deep_agent_factory", "prepared_subagent_catalog"):
            old.setattr(f"{runtime}.{module}.HELPER", DEFAULT_GENERAL_PURPOSE_DESCRIPTION)
        yield old


@everywhere
@pytest.mark.parametrize("linked", [False, True], ids=["general-purpose", "linked"])
async def test_a_helper_that_waited_for_an_approval_goes_on_after_the_update(
    chat: ClaudeChat, prepared: bool, linked: bool, before_update: pytest.MonkeyPatch
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    await _instruct(chat)
    await chat.ask_before("write_file")
    name = await chat.add_helper("write_file") if linked else "general-purpose"
    path = f"/conversations/{chat.id}/report.md"
    save = {**tool_use("write_file", {"file_path": path, "content": "표"}), "id": "toolu_save"}
    _, helper = await _hand_over(chat, name, [save])
    assert (await chat.last_run()).status == "interrupted"

    before_update.undo()
    assert (await chat.resume({"type": "approve"})).status == "completed"
    after = chat.requests[-2]
    assert tools_of(after)["glob"] != tools_of(helper)["glob"]
    assert COMMON not in system_of(helper) and COMMON in system_of(after)
    assert f"Updated file {path}" in told(after)


ONE = {"question": "어느 분기인가요?", "type": "single_select"}
FORMS = {
    "one question": {"questions": [{**ONE, "options": [{"label": "3분기"}, {"label": "4분기"}]}]},
    "more questions": {
        "title": "보고서",
        "questions": [
            {**ONE, "options": [{"label": "3분기", "description": "7월부터"}]},
            {"question": "제목은 무엇인가요?", "type": "text"},
        ],
    },
    "before: a sentence": {"question": "어느 분기인가요?", "options": ["3분기", "4분기"]},
    "before: a list": {
        "mode": "option_list",
        "question": "어느 분기인가요?",
        "options": [{"id": "q3", "label": "3분기"}, {"id": "q4", "label": "4분기"}],
        "minSelections": 1,
        "maxSelections": 2,
    },
    "before: steps": {
        "mode": "question_flow",
        "title": "보고서",
        "questions": [{**ONE, "id": "quarter", "options": [{"id": "q3", "label": "3분기"}]}],
    },
}


@everywhere
@pytest.mark.parametrize("form", FORMS)
async def test_a_question_of_every_form_is_shown_and_answered(
    chat: ClaudeChat, prepared: bool, form: str
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    chat.wire.script = [[tool_use("ask_user", FORMS[form])], SAID]
    message = {"id": "00000000-0000-4000-8000-000000000001", "role": "user", "content": "보고서"}
    shown = await chat.post(messages=[message])
    assert (await chat.last_run()).status == "interrupted"
    assert "어느 분기인가요?" in shown.text.rsplit("RUN_FINISHED", 1)[-1]

    answered = await chat.resume({"type": "respond", "message": "3분기"})
    assert answered.status == "completed"
    assert "3분기" in told(chat.requests[-1])
