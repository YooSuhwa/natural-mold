"""Only the main agent has a plan to run a script, so a helper is told that it cannot run one."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent_runtime import moldy_refused_calls, skill_executor
from app.agent_runtime.moldy_refused_calls import NO_CHILD_SCRIPT
from app.agent_runtime.skill_executor import SkillRunResult
from app.config import settings
from app.models.conversation_run import ConversationRun
from tests.anthropic_wire import tool_use
from tests.authz.d04_support import authz as authz
from tests.claude_chat import ClaudeChat
from tests.claude_requests import Request
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_main_skills import COMMAND
from tests.test_moldy_sent_requests import SAID, told
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_told_skill_paths import documents, link_documents, told_folder
from tests.test_told_skill_paths import writer as writer

pytestmark = pytest.mark.parametrize("talk", ["ordinary"], indirect=True)
helpers = pytest.mark.parametrize("linked", [False, True], ids=["general-purpose", "linked"])
answers = pytest.mark.parametrize("answer", ["approve", "reject"])


async def hand_over(
    writer: ClaudeChat, linked: bool, *also: dict[str, Any], asks_before: tuple[str, ...] = ()
) -> ConversationRun:
    """The run once a helper called the script of its own skill, and ``also`` in the same reply."""
    name = "general-purpose"
    if linked:
        name = await writer.add_helper(*asks_before)
        await link_documents(name)
    folder = await told_folder(writer)
    if linked:
        folder = folder.replace(folder.split("/")[4], name)
    task = {"subagent_type": name, "description": "보고서를 문서로 만들어 주세요"}
    script = tool_use("execute_in_skill", {"skill_directory": folder, "command": COMMAND})
    writer.wire.script = [
        [{**tool_use("task", task), "id": "toolu_task"}],
        [{**script, "id": "toolu_script"}, *also],
        SAID,
        SAID,
    ]
    return await writer.ask("보고서를 맡겨 주세요")


def script_tool(request: Request) -> dict[str, Any]:
    return next(tool for tool in request["tools"] if tool["name"] == "execute_in_skill")


async def go_on(writer: ClaudeChat) -> str:
    writer.wire.script = [SAID]
    return (await writer.ask("고마워요")).status


@helpers
async def test_the_helper_is_told_instead_of_a_card(writer: ClaudeChat, linked: bool) -> None:
    run = await hand_over(writer, linked)

    assert run.status == "completed"
    root, *_, helper, back, _ = writer.requests
    assert NO_CHILD_SCRIPT in told(back)
    assert script_tool(helper) == script_tool(root)
    assert await documents() == []
    assert await go_on(writer) == "completed"


async def test_a_card_for_another_call_of_the_same_reply_is_still_shown(writer: ClaudeChat) -> None:
    path = f"/conversations/{writer.id}/report.md"
    save = {**tool_use("write_file", {"file_path": path, "content": "보고서"}), "id": "toolu_save"}
    run = await hand_over(writer, True, save, asks_before=("write_file",))
    assert run.status == "interrupted"
    assert (await writer.resume({"type": "approve"})).status == "completed"

    assert NO_CHILD_SCRIPT in told(writer.requests[-2])
    assert f"Updated file {path}" in told(writer.requests[-2])


@helpers
@answers
async def test_a_chat_that_stopped_at_the_card_before_goes_on(
    writer: ClaudeChat, linked: bool, answer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as before:
        before.setattr(moldy_refused_calls, "without_scripts", list)
        assert (await hand_over(writer, linked)).status == "interrupted"
    assert (await writer.resume({"type": answer})).status == "completed"

    reason = NO_CHILD_SCRIPT if answer == "approve" else "User rejected the tool call"
    assert reason in told(writer.requests[-2])
    assert await documents() == []
    assert await go_on(writer) == "completed"


@helpers
async def test_a_company_without_plans_still_runs_it_once_it_is_approved(
    writer: ClaudeChat, linked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ran(*_: Any, **__: Any) -> SkillRunResult:
        return SkillRunResult(stdout="문서를 만들었습니다.", stderr="", returncode=0)

    monkeypatch.setattr(skill_executor, "_run_sandboxed", ran)
    monkeypatch.setattr(settings, "skill_policy_mode", "legacy")
    assert (await hand_over(writer, linked)).status == "interrupted"
    assert (await writer.resume({"type": "approve"})).status == "completed"

    assert "문서를 만들었습니다." in told(writer.requests[-2])
