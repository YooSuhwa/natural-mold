"""An agent runs the script of a skill in the folder that it was told of."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import settings
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.conversation_artifact import ConversationArtifact
from app.models.skill import AgentSkillLink, Skill
from tests.anthropic_wire import direct_claude, tool_use
from tests.authz.d04_support import authz as authz
from tests.authz.unit_scope_fixture import create_test_credential
from tests.claude_chat import ChatWire, ClaudeChat
from tests.conftest import TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_reference import _conversation
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_main_skills import COMMAND, attach_documents, skill_file
from tests.test_moldy_sent_requests import CTX, SAID, Talk, told
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_chats import _use_prepared_runs

pytestmark = pytest.mark.parametrize("talk", ["ordinary"], indirect=True)


async def link_documents(agent: str | UUID) -> None:
    async with TestSession() as own:
        named = Agent.id == agent if isinstance(agent, UUID) else Agent.runtime_name == agent
        user = (await own.scalars(select(Agent).where(named))).one()
        skill = await own.scalar(select(Skill.id).where(Skill.slug == "docx-document"))
        own.add(AgentSkillLink(agent_id=user.id, skill_id=skill))
        await own.commit()


@pytest.fixture
async def writer(talk: Talk, db: Any, monkeypatch: Any, tmp_path: Any) -> AsyncIterator[ClaudeChat]:
    """A chat with an agent of the person's own that has a document skill."""
    await attach_documents(talk, db, monkeypatch, tmp_path)
    async with TestSession() as own:
        main = await own.get_one(Agent, UUID(talk.address["agent_id"]))
        key = CredentialCreation("anthropic", "Claude", {"api_key": "sk-ant-fixture"})
        agent = Agent(
            org_id=main.org_id,
            tenant_id=main.tenant_id,
            user_id=main.user_id,
            model_id=main.model_id,
            llm_credential_id=(await create_test_credential(own, key, CTX)).id,
            name="문서 담당",
            system_prompt="문서를 만듭니다.",
        )
        own.add(agent)
        await own.flush()
        chat = await _conversation(own, agent, "보고서", source="ui")
        await own.commit()
    await link_documents(agent.id)
    wire = ChatWire()
    with direct_claude(monkeypatch, wire):
        yield ClaudeChat(talk.client, chat.id, agent.id, talk.saver, wire)


async def told_folder(writer: ClaudeChat) -> str:
    writer.wire.script = [SAID]
    await writer.ask("안녕하세요")
    return skill_file(writer.requests[0], "docx-document").removesuffix("/SKILL.md")


async def make_document(writer: ClaudeChat, folder: str) -> str:
    """How the run stands once the model asked for a document in ``folder``."""
    call = tool_use("execute_in_skill", {"skill_directory": folder, "command": COMMAND})
    writer.wire.script = [[{**call, "id": f"toolu_{len(writer.requests)}"}], SAID]
    return (await writer.ask("보고서를 문서로 만들어 주세요")).status


async def documents() -> list[str]:
    async with TestSession() as own:
        ready = ConversationArtifact.status == "ready"
        return list(await own.scalars(select(ConversationArtifact.logical_path).where(ready)))


@pytest.mark.parametrize("path", ["told", "short"])
async def test_the_script_runs_once_it_is_approved(writer: ClaudeChat, path: str) -> None:
    folder = await told_folder(writer)
    if path == "short":
        folder = f"/runtime/{writer.id}/skills/docx-document"
    assert await make_document(writer, folder) == "interrupted"
    assert await documents() == []
    await writer.resume({"type": "approve"})

    assert "OUTPUT_FILES: report.docx" in told(writer.requests[-1])
    assert await documents() == ["report.docx"]


async def test_a_script_asked_for_with_its_input_waits_for_approval_once_the_input_is_saved(
    writer: ClaudeChat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "conversation_output_dir", str(tmp_path / "data/conversations"))
    folder = await told_folder(writer)
    draft = f"/conversations/{writer.id}/.moldy-work/report.json"
    saved = {"file_path": draft, "content": '{"title": "보고서"}'}
    run = {
        "skill_directory": folder,
        "command": COMMAND.replace(
            "examples/e2e-docx.json", '"$OUTPUTS_DIR/.moldy-work/report.json"'
        ),
    }
    both = [
        {**tool_use("write_file", saved), "id": "toolu_save"},
        {**tool_use("execute_in_skill", run), "id": "toolu_early"},
    ]
    writer.wire.script = [both, [{**tool_use("execute_in_skill", run), "id": "toolu_again"}], SAID]
    assert (await writer.ask("보고서를 문서로 만들어 주세요")).status == "interrupted"
    asked = await writer.resume({"type": "approve"})

    assert "입력 파일이 아직 없어요" in told(writer.requests[-1])
    assert asked.status == "interrupted"


@pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])
async def test_the_agent_and_its_helpers_are_told_of_their_skills_once(
    writer: ClaudeChat, prepared: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deep Agents would list them again, with rules of its own, for each of them."""
    helpers = ["general-purpose"]
    if prepared:
        monkeypatch.setattr(settings, "execution_contract_mode", "off")
        await _use_prepared_runs(writer)
    else:
        helpers.append(await writer.add_helper())
        await link_documents(helpers[-1])
    for name in helpers:
        work = {"subagent_type": name, "description": "보고서를 문서로 만들어 줘"}
        call = {**tool_use("task", work), "id": f"toolu_{name}"}
        writer.wire.script = [[call], SAID, SAID]
        assert (await writer.ask(f"{name}에 맡겨 주세요")).status == "completed"

    assert len(writer.requests) == 3 * len(helpers)
    for request in writer.requests:
        told_of = "".join(block["text"] for block in request["system"])
        assert told_of.count("docx-document/SKILL.md") == 1 and "Skills System" not in told_of
    rows = [row.checkpoint["channel_values"] async for row in writer.saver.alist(None)]
    loaded = [row["skills_metadata"] for row in rows if row.get("skills_metadata")]
    assert "docx-document" in str(loaded[-1])
    assert {run.llm_path == "lease" for run in await writer.runs()} == {prepared}


async def test_no_other_folder_is_taken(writer: ClaudeChat) -> None:
    """The person is not asked, not even for the same skill of an agent that this one calls."""
    helper = await writer.add_helper()
    await link_documents(helper)
    folder = await told_folder(writer)
    own = folder.split("/")[4]
    others = [
        folder.replace(own, helper),
        folder.replace(own, "agent_00000000"),
        folder.replace(str(writer.id), str(uuid4())),
        folder.replace(f"/agents/{own}", "/agents"),
        folder.removeprefix("/runtime"),
        f"{folder}/scripts/docx-document",
        f"{folder}/../docx-document",
        f"{folder}/.",
        f"/runtime/{writer.id}/agents/{own}/../{own}/skills/docx-document",
        f"/runtime/{writer.id}/agents/{helper}/../../skills/docx-document",
        "docx-document",
    ]
    assert folder == f"/runtime/{writer.id}/agents/{own}/skills/docx-document" and own != helper
    for other in others:
        assert await make_document(writer, other) == "completed", other
        assert "요청 정보가 달라져 중단했어요" in told(writer.requests[-1]), other
    assert await documents() == []
