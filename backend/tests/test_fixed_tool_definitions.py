"""The model is sent the same tools and system text in every turn of a chat."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_refused_calls import GOAL_TURN
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_runs.inbox import AgentInput, admit_inbox_post
from app.conversation_runs.sources import AgentSource
from app.credentials import connection_requirements as requirements
from app.credentials import service
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink, Tool
from app.services import chat_service, queue_result_access
from app.services.conversation_run_queue_persistence import InputSender
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from app.skills.intake import scanner, workflow
from tests.anthropic_wire import THINKING, text, tool_use
from tests.authz.e01_support import add_skill, seed
from tests.authz.f05_support import identity, loaded, per_user_tool, shared_agent
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.claude_chat import ClaudeChat
from tests.conftest import TEST_USER_ID, TestSession
from tests.feature_setting_helpers import set_company_default
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.skill_intake.test_workflow import ROOT, run_job, safe
from tests.test_chat_steer_branch import _rollover
from tests.test_conversation_reference import _conversation
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_request_prefix_chats import (
    COST,
    RATE,
    SALES,
    _changed_from,
    _goal_given_up,
    _tell_goal,
    _use_prepared_runs,
)
from tests.test_request_prefix_chats import chat as chat

OWNER: dict[str, Any] = {
    "user_id": TEST_USER_ID,
    "org_id": TEST_ORG_ID,
    "tenant_id": TEST_TENANT_ID,
}
BLOG = "naver_search_blog"
WIKI = "search_pages"
SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}


def _tools(request: dict[str, Any]) -> list[str]:
    return [tool["name"] for tool in request["tools"]]


async def _link_services(chat: ClaudeChat, *, pages: int = 1) -> None:
    """A blog search of Moldy's own and an MCP server that each person connects."""
    async with TestSession() as db:
        blog = Tool(
            name="블로그 검색",
            definition_key=BLOG,
            parameters={},
            credential_mode="per_user",
            credential_definition_key="naver_search",
            **OWNER,
        )
        server = McpServer(
            name="Wiki",
            transport="streamable_http",
            url="https://wiki.example.test/mcp",
            headers={},
            env_vars={},
            credential_mode="per_user",
            credential_definition_key="http_bearer",
            **OWNER,
        )
        db.add_all((blog, server))
        await db.flush()
        for number in range(pages):
            page = McpTool(
                server_id=server.id,
                name=f"{WIKI}_{number:02d}" if number else WIKI,
                description="Search the wiki"
                + " and explain what each page is about" * (pages - 1),
                input_schema=SCHEMA,
                enabled=True,
                review_state="approved",
                approved_fingerprint="f" * 64,
            )
            db.add(page)
            await db.flush()
            db.add(AgentMcpToolLink(agent_id=chat.agent_id, mcp_tool_id=page.id, required=False))
        db.add(AgentToolLink(agent_id=chat.agent_id, tool_id=blog.id, required=False))
        await db.commit()


async def _connect() -> None:
    async with TestSession() as db:
        for kind, target, key, values in (
            ("tool", Tool, "naver_search", {"client_id": "a", "client_secret": "b"}),
            ("mcp_server", McpServer, "http_bearer", {"token": "wiki-token"}),
        ):
            resource = await db.scalar(select(target.id))
            made = await service.create(
                db, CredentialCreation(key, key, values), unit_context(TEST_USER_ID)
            )
            await db.flush()
            db.add(
                ResourceCredentialBinding(
                    resource_type=kind, resource_id=resource, credential_id=made.id, **OWNER
                )
            )
        await db.commit()


async def _disconnect() -> None:
    async with TestSession() as db:
        await db.execute(delete(ResourceCredentialBinding))
        await db.commit()


@pytest.fixture
def cards(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", True)
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard_policy.async_session", TestSession
    )


@pytest.mark.parametrize(
    ("called", "agent"),
    [(BLOG, "ordinary"), (WIKI, "ordinary"), (WIKI, "prepared"), (WIKI, "split")],
)
async def test_a_service_connected_in_the_middle_of_a_chat(
    chat: ClaudeChat, cards: None, called: str, agent: str
) -> None:
    if agent == "prepared":
        await _use_prepared_runs(chat)
    if agent == "split":
        await chat.add_helper()
    await _link_services(chat)
    chat.wire.script = [[THINKING, tool_use(called, {"query": "매출"}, "toolu_call")]]
    asked = await chat.ask(SALES)
    assert asked.status == "interrupted"
    await chat.resume({"type": "respond", "message": "skip", "attempt": 1})
    await _connect()
    await chat.ask(COST)
    await _disconnect()
    await chat.ask(RATE)

    _changed_from(chat)
    assert {BLOG, WIKI} <= set(_tools(chat.requests[0]))
    assert "연결 필요" not in str(chat.requests[0]["system"])
    assert "do not ask for account details" in str(chat.requests[1]["messages"][-1])


async def test_a_service_with_many_tools_connected_later(chat: ClaudeChat, cards: None) -> None:
    """Its tools are many enough to be searched for, whether it is connected or not."""
    await _link_services(chat, pages=40)
    await chat.ask(SALES)
    await _connect()
    await chat.ask(COST)

    _changed_from(chat)
    assert "tool_search" in _tools(chat.requests[0])
    assert WIKI not in _tools(chat.requests[0])


async def _install_skill(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, *files: tuple[str, bytes]
) -> None:
    monkeypatch.setattr(scanner, "scan", safe)
    body = b"---\nname: budget\ndescription: Summarize budgets\n---\nMake a table."
    file = ("budget.skill", workflow.pack([("SKILL.md", body), *files]))
    sent = await chat.client.post(ROOT, headers={"Idempotency-Key": "in"}, files={"file": file})
    url = f"{ROOT}/{sent.json()['id']}"
    await run_job()
    checked = (await chat.client.get(url)).json()
    done = await chat.client.post(
        f"{url}/commit",
        headers={"Idempotency-Key": "install"},
        json={key: checked[key] for key in ("report_digest", "decision_digest")},
    )
    assert done.status_code == 201, done.text
    async with TestSession() as db:
        db.add(AgentSkillLink(agent_id=chat.agent_id, skill_id=UUID(done.json()["skill_id"])))
        await db.commit()


async def test_a_server_that_stopped_answering(chat: ClaudeChat, cards: None) -> None:
    await _link_services(chat)
    await _connect()
    await chat.ask(SALES)
    async with TestSession() as db:
        await db.execute(update(McpServer).values(status="unreachable"))
        await db.commit()
    await chat.ask(COST)

    _changed_from(chat)
    assert WIKI in _tools(chat.requests[0])


async def test_a_skill_names_its_tool_before_the_service_is_connected(
    chat: ClaudeChat, cards: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs = f"""tool_dependencies:
  - {{key: blog, definition_key: {BLOG}}}
  - {{key: wiki, mcp: {{origin: https://wiki.example.test, tool: {WIKI}}}}}
"""
    await _link_services(chat)
    await _install_skill(chat, monkeypatch, ("agents/moldy.yaml", needs.encode()))
    await chat.ask(SALES)
    await _connect()
    await chat.ask(COST)

    _changed_from(chat)
    said = str(chat.requests[0]["system"])
    assert f"For `blog` use the attached tool `{BLOG}`." in said
    assert f"For `wiki` use the attached tool `{WIKI}`." in said


async def _set_up(chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, agent: str) -> None:
    if agent == "helper":
        await chat.add_helper()
    if agent == "skill":
        await _install_skill(chat, monkeypatch)
    if agent.startswith("services"):
        await _link_services(chat)
    if agent == "services":
        await _connect()


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("agent", ["alone", "helper", "skill", "services", "services_to_connect"])
async def test_the_runs_that_continue_a_goal(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, cards: None, agent: str, prepared: bool
) -> None:
    """They are started like the user's runs, on the same path."""
    set_company_default(monkeypatch, "chat.goals", True)
    if prepared:
        await _use_prepared_runs(chat)
    await _set_up(chat, monkeypatch, agent)
    await _tell_goal(chat, "보고서 완성", 0)
    await chat.ask(SALES)
    await _goal_given_up()

    asked, *automatic = await chat.runs()
    assert [run.llm_path for run in automatic] == [asked.llm_path] * 2
    assert (asked.llm_path == "lease") is (prepared and agent == "alone")
    _changed_from(chat)


async def _every_job(db: AsyncSession, *_: Any, job_ids: set[UUID], **__: Any) -> dict[UUID, UUID]:
    jobs = await db.scalars(select(IndependentChatJob).where(IndependentChatJob.id.in_(job_ids)))
    return {job.id: job.child_conversation_id for job in jobs}


async def _start_by_itself(chat: ClaudeChat, source: str) -> None:
    """Another agent wrote, or an instruction was left over when the last run ended."""
    async with TestSession() as db:
        here = await db.get_one(Conversation, chat.id)
        agent = await db.get_one(Agent, chat.agent_id)
        asked = (await chat.runs())[-1]
        if source == "steer":
            await _rollover(db, asked, 1)
        else:
            other = await _conversation(db, agent, "지난 회의", source="ui")
            sent = ConversationRun(
                conversation_id=other.id,
                agent_id=agent.id,
                user_id=here.user_id,
                org_id=here.org_id,
                tenant_id=here.tenant_id,
                source="chat",
                status="completed",
                is_active=False,
            )
            db.add(sent)
            await db.flush()
            job = IndependentChatJob(
                tenant_id=here.tenant_id,
                org_id=here.org_id,
                user_id=here.user_id,
                parent_agent_id=agent.id,
                parent_run_id=asked.id,
                parent_conversation_id=here.id,
                child_agent_id=agent.id,
                child_run_id=sent.id,
                child_conversation_id=other.id,
                request_id=uuid4(),
                request_digest="a" * 64,
                capability_sha256="b" * 64,
                origin="agent",
                tool_call_id="toolu_job",
            )
            db.add(job)
            await db.flush()
            post = AgentInput(
                conversation_id=chat.id,
                context=unit_context(TEST_USER_ID),
                source=cast(AgentSource, source),
                text="조사 결과: 백만 원",
                delivery_key=source,
                sender=InputSender(other.id, sent.id, job.id),
                details={"from-title": "지난 회의", "agent-name": "조사", "status": "success"},
            )
            assert (await admit_inbox_post(db, post)).created
            await db.commit()
    await dispatch_next_for_conversation(chat.id)
    assert (await chat.last_run()).id != asked.id


@pytest.mark.parametrize(
    "source", ["conversation_message", "conversation_reply", "subagent_result", "steer"]
)
@pytest.mark.parametrize(
    ("agent", "prepared"), [("alone", False), ("alone", True), ("skill", True)]
)
async def test_a_run_that_starts_without_a_question(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, source: str, agent: str, prepared: bool
) -> None:
    """It keeps the calculator, the user's time zone and the path of the question before it."""
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(queue_result_access, "readable_job_conversations", _every_job)
    if prepared:
        await _use_prepared_runs(chat)
    await _set_up(chat, monkeypatch, agent)
    chat.client.headers["X-Moldy-Timezone"] = "America/New_York"
    await chat.ask(SALES)
    await _start_by_itself(chat, source)
    await chat.ask(COST)

    asked, started, _ = await chat.runs()
    assert started.llm_path == asked.llm_path
    assert "calculator" in _tools(chat.requests[2])
    assert "America/New_York" in str(chat.requests[2]["system"])
    _changed_from(chat)


def _results(request: dict[str, Any]) -> dict[str, str]:
    """What the calls of the last answer returned, as the model reads it."""
    blocks = request["messages"][-1]["content"]
    return {
        block["tool_use_id"]: str(block["content"])
        for block in blocks
        if block["type"] == "tool_result"
    }


@pytest.mark.parametrize("agent", ["alone", "helper", "services", "services_to_connect"])
async def test_a_run_that_continues_a_goal_does_only_what_it_may(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, cards: None, agent: str
) -> None:
    """Its other calls are answered before a card asks the user, and it goes on to an answer."""
    set_company_default(monkeypatch, "chat.goals", True)
    if agent == "alone":
        await _use_prepared_runs(chat)
    await _set_up(chat, monkeypatch, agent)
    await chat.ask_before(BLOG, WIKI, "task", "write_file")
    elsewhere = {"file_path": "/agents/notes.md", "content": "메모"}
    delegate = {"description": "매출 조사", "subagent_type": "general-purpose"}
    calls = {
        "toolu_task": tool_use("task", delegate, "toolu_task"),
        "toolu_write": tool_use("write_file", elsewhere, "toolu_write"),
        "toolu_unknown": tool_use("send_mail", {}, "toolu_unknown"),
    }
    if agent.startswith("services"):
        calls |= {
            f"toolu_{name}": tool_use(name, {"query": "매출"}, f"toolu_{name}")
            for name in (BLOG, WIKI)
        }
    today = tool_use("current_datetime", {}, "toolu_today")
    chat.wire.script = [
        [text("먼저 정리했습니다.")],
        [THINKING, *calls.values(), today],
        [text("남은 일을 적었습니다.")],
    ]
    await _tell_goal(chat, "보고서 완성", 0)
    await chat.ask(SALES)
    await _goal_given_up()

    assert {run.status for run in await chat.runs()} == {"completed"}
    refused = {ident: GOAL_TURN in told for ident, told in _results(chat.requests[2]).items()}
    assert refused == {**dict.fromkeys(calls, True), "toolu_today": False}
    _changed_from(chat)
    await chat.protect("block")
    assert (await chat.ask(COST)).status == "completed"


async def _recorded_approval() -> UUID:
    async with asyncio.timeout(30):
        while True:
            async with TestSession() as db:
                if found := await db.scalar(select(ApprovalRequest.id)):
                    return found
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("answered_in", ["chat", "inbox"])
async def test_a_run_that_continues_a_goal_goes_on_after_an_approval(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, answered_in: str
) -> None:
    set_company_default(monkeypatch, "chat.goals", True)
    monkeypatch.setattr("app.approvals.recording.async_session", TestSession)
    await chat.add_helper()
    await chat.ask_before("write_file")
    report = {"file_path": f"/conversations/{chat.id}/report.md", "content": "# 매출"}
    chat.wire.script = [
        [text("먼저 정리했습니다.")],
        [THINKING, tool_use("write_file", report, "toolu_write")],
        [text("보고서를 저장했습니다.")],
    ]
    await _tell_goal(chat, "보고서 완성", 0)
    assert (await chat.ask(SALES)).status == "interrupted"
    if answered_in == "chat":
        await chat.resume({"type": "approve"})
    else:
        asked = await _recorded_approval()
        answer = {"decisions": [{"type": "approve"}]}
        sent = await chat.client.post(f"/api/approvals/{asked}/decision", json=answer)
        assert sent.status_code == 200, sent.text
    assert (await chat.last_run()).status == "completed"

    assert "Updated file" in _results(chat.requests[2])["toolu_write"]
    _changed_from(chat)


async def test_a_room_gets_no_stand_in_for_a_built_in_tool(db: AsyncSession, cards: None) -> None:
    rows = await seed_unit_room_execution(db)
    authz = AuthzService(FakeAuthz(), mode="legacy")
    context = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=authz)
    agent = await db.get_one(Agent, context.agent_id)
    await per_user_tool(db, agent, owner=TEST_USER_ID)
    skipped: list[dict[str, Any]] = []
    await chat_service.build_tools_config(
        await loaded(db, agent),
        context=context,
        db=db,
        identity=identity(agent, TEST_USER_ID),
        authz=authz,
        skipped=skipped,
    )
    [item] = skipped
    assert item["resource"]["type"] == "tool"
    assert requirements.SUBSTITUTE_KEY not in item


@pytest.mark.parametrize("prepared", [False, True])
async def test_the_tools_are_listed_by_name(chat: ClaudeChat, prepared: bool) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    await chat.ask(SALES)

    given = ["ask_user", "calculator", "current_datetime", "resolve_relative_date"]
    assert [name for name in _tools(chat.requests[0]) if name in given] == given


async def test_the_skills_are_listed_by_name(db: AsyncSession) -> None:
    await seed(db)
    agent = await shared_agent(db)
    for slug in ("notes", "budget", "writing"):
        skill = await add_skill(db, owner=OWNER["user_id"], slug=slug)
        db.add(AgentSkillLink(agent_id=agent.id, skill_id=skill.id))
    await db.commit()
    tree = await loaded(db, agent)
    links = sorted(tree.skill_links, key=lambda link: link.skill.slug, reverse=True)

    skills = chat_service.build_agent_skills(
        tree, unit_context(TEST_USER_ID), plan=cast(Any, SimpleNamespace(skill_links=links))
    )

    assert [skill["slug"] for skill in skills] == ["budget", "notes", "writing"]
