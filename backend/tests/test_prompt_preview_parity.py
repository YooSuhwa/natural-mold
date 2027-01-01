"""The preview in an agent's settings shows what its next run sends to the model."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from typing import Any, get_args
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import schedule_stop, trigger_executor
from app.agent_runtime.middleware_registry import MIDDLEWARE_REGISTRY
from app.agent_runtime.runtime.instructions import run_instructions, with_rule
from app.agent_runtime.runtime_policy import (
    AsyncSubagentsPolicyV1,
    AsyncSubagentV1,
    FilesystemPolicyV1,
    ReferencePolicyV1,
    RuntimePolicyV1,
    TodoPolicyV1,
    runtime_policy_to_json,
)
from app.agent_runtime.trigger_calendar import capture, firing_scope
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.authz.service_types import AuthzMode
from app.config import settings
from app.conversation_gate.model_middleware import PLACEHOLDER_GUIDANCE
from app.database import Base
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.agent_trigger import AgentTrigger
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.guardrail_template import GuardrailTemplate, GuardrailTemplateVersion
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.memory import AgentMemorySettings, UserMemorySettings
from app.models.model import Model
from app.models.organization import Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.resource_policy import ResourcePolicy
from app.models.tool import AgentToolLink, Tool
from app.models.user import User
from app.schemas.prompt_preview import BlockOrigin, PreviewInput
from app.services import memory_profile, prepared_trigger_entry, run_preview
from app.services.prompt_preview import preview, system_blocks
from app.tool_gateway.catalog import selected_catalog
from tests.authz.agent_route_fixture import ME, authz_override
from tests.authz.agent_route_fixture import enforce as enforce_agents
from tests.authz.e01_support import seed
from tests.authz.f05_support import CALLER, OWNER, loaded, shared_agent
from tests.authz.shared_agent_support import screen_request
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.claude_chat import ClaudeChat
from tests.claude_requests import Request
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_fixed_tool_definitions import WIKI, _connect, _install_skill, _link_services
from tests.test_fixed_tool_definitions import cards as cards
from tests.test_instructions_on_every_path import ZONE, _another, _save_key, _told
from tests.test_instructions_on_every_path import named as named
from tests.test_request_prefix_chats import SALES, _use_prepared_runs
from tests.test_request_prefix_chats import chat as chat
from tests.test_shared_memo_in_chats import MEMO, Write
from tests.test_shared_memo_in_chats import write as write
from tests.test_tool_manifest_preview_p18 import (
    _allowed,
    _connection,
    _no_refresh,
    _oauth_connection,
    _server,
)

OWN_LINES = re.compile(r"\n- (?:사용자 표시 이름|대화 폴더|스킬 폴더): .*")
"""The lines that differ from chat to chat, which a preview has no chat for."""


async def _preview(chat: ClaudeChat, draft: dict[str, Any] | None = None, **context: Any) -> Any:
    body = {"agent_id": str(chat.agent_id), "draft": draft or {}, "context": context}
    shown = await chat.client.post("/api/agents/prompt-preview", json=body)
    assert shown.status_code == 200, shown.text
    return shown.json()


def _names(tools: list[Any]) -> list[str]:
    return sorted(tool["name"] for tool in tools)


def _assert_sent(shown: Any, request: Request) -> None:
    told = OWN_LINES.sub("", _told(request))
    assert "\n\n".join(block["text"] for block in shown["blocks"] if block["text"]) == told
    assert _names(shown["tools"]) == _names(request["tools"])
    delegates = any(tool["origin"] == "delegation" for tool in shown["tools"])
    assert ("자료를 찾습니다." in str(request["tools"])) is delegates


@pytest.fixture
def weighed(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The descriptions whose length decides whether the model has to search for its tools."""
    found: dict[str, str] = {}

    def choose(model: Any, tools: Any) -> Any:
        found.update((tool.name, tool.description) for tool in tools)
        return selected_catalog(model, tools)

    monkeypatch.setattr(run_preview, "selected_catalog", choose)
    return found


def _assert_weighed(weighed: dict[str, str], request: Request) -> None:
    sent = {tool["name"]: tool.get("description") for tool in request["tools"]}
    assert weighed
    assert weighed == {name: sent.get(name) for name in weighed}


def _open_screen(body: Any) -> dict[str, Any]:
    """What the settings screen asks a preview of, with nothing changed on it."""
    unused = {"name", "description", "opener_questions", "shown_link_ids"}
    sent = {name: value for name, value in screen_request(body).items() if name not in unused}
    for name, rows in (("pinned_tool_ids", "tools"), ("pinned_mcp_tool_ids", "mcp_tools")):
        sent[name] = [row["id"] for row in body[rows] if row.get("pinned")]
    return sent


async def _company(**guardrails: Any) -> None:
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, TEST_TENANT_ID)
        tenant.settings = {**tenant.settings, "guardrails": {"mode": "off", **guardrails}}
        await db.commit()


async def _remember(chat: ClaudeChat, *lines: str) -> None:
    body = {"lines": [{"text": line} for line in lines]}
    saved = await chat.client.put("/api/me/memory-profile/user_profile", json=body)
    assert saved.status_code == 200, saved.text


async def _read_only(chat: ClaudeChat) -> None:
    policy = RuntimePolicyV1(
        version=1,
        filesystem=FilesystemPolicyV1(mode="inspect"),
        todo=TodoPolicyV1(enabled=False),
    )
    async with TestSession() as db:
        (await db.get_one(Agent, chat.agent_id)).runtime_policy = runtime_policy_to_json(policy)
        await db.commit()


async def _switch_off(*keys: str) -> None:
    """The company turns these off, each by a setting of its own."""
    async with TestSession() as db:
        db.add_all(
            ResourcePolicy(tenant_id=TEST_TENANT_ID, org_id=None, resource_key=key, enabled=False)
            for key in keys
        )
        await db.commit()


async def _helper_id() -> UUID:
    async with TestSession() as db:
        return (await db.scalars(select(AgentSubAgentLink.sub_agent_id))).one()


async def _ask_before_every_tool() -> None:
    template = GuardrailTemplate(
        id=uuid4(), tenant_id=TEST_TENANT_ID, name="승인", status="published", published_version=1
    )
    rule = {"id": "ask", "stages": ["tool_args"], "packs": ["common"], "action": "approval"}
    template.draft_rules = [{**rule, "entities": ["EMAIL"]}]
    async with TestSession() as db:
        version = {"tenant_id": TEST_TENANT_ID, "template_id": template.id, "version": 1}
        db.add_all([template, GuardrailTemplateVersion(**version, rules=template.draft_rules)])
        await db.commit()
        await _company(mode="enforced", default_template=f"company:{template.id}")


async def _work_in_the_background(chat: ClaudeChat, *, recalls: bool) -> None:
    """The linked agent may be given work that the chat does not wait for."""
    async with TestSession() as db:
        helper = await db.get_one(Agent, await _helper_id())
        helper.runtime_policy = runtime_policy_to_json(RuntimePolicyV1(version=1))
        db.add(AgentMemorySettings(agent_id=helper.id, memory_policy_override="off"))
        chosen = AsyncSubagentsPolicyV1(agents={str(helper.id): AsyncSubagentV1()})
        past = ReferencePolicyV1(past_conversations=recalls)
        policy = RuntimePolicyV1(version=1, async_subagents=chosen, reference=past)
        (await db.get_one(Agent, chat.agent_id)).runtime_policy = runtime_policy_to_json(policy)
        await db.commit()


async def _add_middleware(chat: ClaudeChat, *types: str, **values: Any) -> None:
    async with TestSession() as db:
        agent = await db.get_one(Agent, chat.agent_id)
        agent.middleware_configs = [{"type": kind, "params": values} for kind in types]
        await db.commit()


CLAUDE_TOOLS = ("anthropic_memory", "anthropic_text_editor", "anthropic_file_search")


@pytest.mark.parametrize(
    ("contract", "has", "path", "sections"),
    [
        ("enforce", "", "ordinary", "files memory"),
        ("enforce", "prepared", "lease", "files memory"),
        ("enforce", "prepared saved_key", "ordinary", "files memory"),
        ("enforce", "helper", "lease", "files memory team"),
        ("enforce", "helper company_setting", "lease", "files memory team"),
        ("enforce", "helper helper_off", "lease", "files memory team"),
        ("enforce", "helper approval_rule", "ordinary", "files memory"),
        ("enforce", "helper background", "ordinary", "files memory"),
        ("enforce", "helper background no_recall", "ordinary", "files memory"),
        ("enforce", "helper skill prepared", "ordinary", "files skills memory"),
        ("enforce", "helper text_skill prepared", "ordinary", "files unchecked_skills memory"),
        ("enforce", "helper services prepared", "ordinary", "files tools memory"),
        ("enforce", "helper helper_services skill prepared", "ordinary", "files skills memory"),
        ("enforce", "claude_tools profile", "ordinary", "files memory"),
        ("enforce", "claude_tools protected", "ordinary", "files memory privacy"),
        ("enforce", "skill", "ordinary", "files skills memory"),
        ("enforce", "text_skill", "ordinary", "files unchecked_skills memory"),
        ("enforce", "text_skill prepared", "ordinary", "files unchecked_skills memory"),
        ("enforce", "services", "ordinary", "files tools memory"),
        ("enforce", "services connected prepared", "ordinary", "files tools memory"),
        ("enforce", "services connected small_window", "ordinary", "files tools memory"),
        ("enforce", "many_tools pinned connected", "ordinary", "files tools memory"),
        ("enforce", "blocked services connected", "ordinary", "files memory"),
        ("enforce", "protected", "ordinary", "files memory privacy"),
        ("enforce", "protected prepared", "lease", "files memory privacy"),
        ("enforce", "read_only", "ordinary", "memory"),
        (
            "enforce",
            "skill services connected helper protected profile",
            "ordinary",
            "files skills tools memory privacy",
        ),
        ("off", "", "ordinary", "files memory"),
        ("off", "helper", "ordinary", "files memory"),
        ("off", "text_skill", "ordinary", "files skills memory"),
        ("off", "text_skill prepared", "lease", "files skills memory"),
        ("off", "services connected prepared", "lease", "files tools memory"),
        ("off", "services prepared", "lease", "files memory"),
        ("off", "services prepared saved_key", "lease", "files memory"),
        ("off", "helper prepared saved_key", "ordinary", "files memory"),
        ("off", "helper helper_services prepared saved_key", "lease", "files memory"),
    ],
)
async def test_a_chat_sends_what_the_preview_shows(
    chat: ClaudeChat,
    named: None,
    cards: None,
    weighed: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    contract: str,
    has: str,
    path: str,
    sections: str,
) -> None:
    monkeypatch.setattr(settings, "execution_contract_mode", contract)
    given = has.split()
    leased = "prepared" in given and "saved_key" not in given
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", not leased)
    if "prepared" in given:
        await _use_prepared_runs(chat)
    if "saved_key" in given:
        await _save_key(chat, monkeypatch)
    if "read_only" in given:
        await _read_only(chat)
    if "helper" in given:
        await chat.add_helper()
    if "skill" in given:
        await _install_skill(chat, monkeypatch)
    if "text_skill" in given:
        await _install_skill(chat, monkeypatch, kind="text")
    if "services" in given:
        await _link_services(chat)
    if "helper_services" in given:
        await _link_services(replace(chat, agent_id=await _helper_id()))
    if "many_tools" in given:
        await _link_services(chat, pages=40)
    if "connected" in given:
        await _connect()
    if "pinned" in given:
        async with TestSession() as db:
            wiki = select(McpTool.id).where(McpTool.name == WIKI).scalar_subquery()
            link = update(AgentMcpToolLink).where(AgentMcpToolLink.mcp_tool_id == wiki)
            await db.execute(link.values(pinned=True))
            await db.commit()
    if "small_window" in given:
        async with TestSession() as db:
            await db.execute(update(Model).values(context_window=16_000))
            await db.commit()
    if "claude_tools" in given:
        await _add_middleware(chat, *CLAUDE_TOOLS)
    if "background" in given:
        await _work_in_the_background(chat, recalls="no_recall" not in given)
    if "approval_rule" in given:
        await _ask_before_every_tool()
    if "company_setting" in given:
        await _switch_off(f"tool:{uuid4()}")
    if "helper_off" in given:
        await _switch_off(f"agent:{await _helper_id()}")
    if "blocked" in given:
        await _company(tool_risk=dict.fromkeys(["external_mutation", "write_internal"], "block"))
    if "profile" in given:
        await _remember(chat, "존댓말로 답한다", "보고서는 표로 정리한다")
    if "protected" in given:
        await chat.protect("redact")
    chat = await _another(chat)

    shown = await _preview(chat)
    previewed = dict(weighed)
    run = await chat.ask(SALES)

    _assert_sent(shown, chat.requests[0])
    searches = "many_tools" in given or "small_window" in given
    if not searches:
        _assert_weighed(previewed, chat.requests[0])
    assert (run.llm_path or "ordinary") == path
    shown_sections = [block["origin"] for block in shown["blocks"]]
    profile = ["profile"] if "profile" in given else []
    added = ["other"] if "claude_tools" in given else []
    assert shown_sections == ["author", "rules", *sections.split(), "chat", *profile, *added]
    assert ("tools_searched" in shown["warnings"]) is searches
    hidden = {"write_file", WIKI} if "blocked" in given else set()
    assert hidden.isdisjoint(_names(shown["tools"]))


@pytest.fixture
def schedules(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for module in (trigger_executor, schedule_stop):
        monkeypatch.setattr(module, "async_session", TestSession)
    leases = tmp_path / "leases"
    monkeypatch.setattr(prepared_trigger_entry, "prepared_run_root_base", lambda: leases)


async def _run_on_schedule(chat: ClaudeChat) -> ConversationRun:
    async with TestSession() as db:
        row = AgentTrigger(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_id=chat.agent_id,
            user_id=TEST_USER_ID,
            trigger_type="interval",
            schedule_config={"interval_minutes": 10},
            input_message=SALES,
            status="active",
            run_count=0,
        )
        db.add(row)
        await db.commit()
    with firing_scope(capture(datetime.now(UTC), {"timezone": ZONE})):
        await trigger_executor.execute_trigger(str(row.id))
    async with TestSession() as db:
        (run,) = (await db.scalars(select(ConversationRun))).all()
    return run


@pytest.mark.parametrize(
    ("prepared", "saves", "has"),
    [
        *product(
            [False, True],
            ["off", "auto"],
            ["", "helper", "text_skill services connected helper profile"],
        ),
        (True, "off", "services"),
        (True, "off", "helper company_setting"),
        (False, "off", "helper helper_off"),
        (False, "off", "claude_tools"),
        (True, "off", "asks_first"),
    ],
)
async def test_a_schedule_sends_what_its_preview_shows(
    chat: ClaudeChat,
    named: None,
    cards: None,
    schedules: None,
    weighed: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    prepared: bool,
    saves: str,
    has: str,
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared)
    await _save_key(chat, monkeypatch)
    given = has.split()
    if "helper" in given:
        await chat.add_helper()
    if "text_skill" in given:
        await _install_skill(chat, monkeypatch, kind="text")
    if "services" in given:
        await _link_services(chat)
    if "connected" in given:
        await _connect()
    if "claude_tools" in given:
        await _add_middleware(chat, *CLAUDE_TOOLS)
    if "company_setting" in given:
        await _switch_off(f"tool:{uuid4()}")
    if "helper_off" in given:
        await _switch_off(f"agent:{await _helper_id()}")
    if "profile" in given:
        await _remember(chat, "존댓말로 답한다")
    async with TestSession() as db:
        mine = await db.get_one(UserMemorySettings, TEST_USER_ID)
        mine.trigger_memory_write_policy = saves
        await db.commit()

    draft: dict[str, Any] = {}
    if "asks_first" in given:
        asked = {"interrupt_on": {"resolve_relative_date": True}}
        draft["middleware_configs"] = [{"type": "human_in_the_loop", "params": asked}]
    shown = await _preview(chat, draft, entry="trigger", timezone=ZONE)
    previewed = dict(weighed)
    saved = await chat.client.put(f"/api/agents/{chat.agent_id}", json=draft)
    assert saved.status_code == 200, saved.text
    run = await _run_on_schedule(chat)

    assert run.status == "completed", run.error_code
    asks = not {"text_skill", "services", "asks_first"}.isdisjoint(given)
    assert (run.llm_path == "lease") is (prepared and saves == "off" and not asks)
    _assert_sent(shown, chat.requests[0])
    _assert_weighed(previewed, chat.requests[0])
    [chat_block] = [block["text"] for block in shown["blocks"] if block["origin"] == "chat"]
    assert f"- 시간대: {ZONE}" in chat_block


@pytest.mark.parametrize("prepared", [False, True])
async def test_a_chat_of_an_agent_with_a_shared_memo_sends_what_the_preview_shows(
    chat: ClaudeChat, write: Write, monkeypatch: pytest.MonkeyPatch, prepared: bool
) -> None:
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", not prepared)
    if prepared:
        await _use_prepared_runs(chat)
    await write(chat, MEMO)
    chat = await _another(chat)
    shown = await _preview(chat)
    run = await chat.ask(SALES)

    _assert_sent(shown, chat.requests[0])
    assert (run.llm_path == "lease") is prepared
    assert "공유 메모" in str(shown) and MEMO not in str(shown)


@pytest.mark.parametrize("has", ["", "services helper"])
async def test_an_agent_that_is_not_saved_yet_sends_what_its_preview_showed(
    chat: ClaudeChat, named: None, cards: None, has: str
) -> None:
    draft: dict[str, Any] = {"system_prompt": "## 공통 규칙\n\n매출을 정리합니다."}
    if has:
        await _link_services(chat, pages=40)
        await _connect()
        await chat.add_helper()
    async with TestSession() as db:
        draft["model_id"] = str((await db.get_one(Agent, chat.agent_id)).model_id)
        if has:
            draft["tool_ids"] = [str(await db.scalar(select(Tool.id)))]
            pages = dict((await db.execute(select(McpTool.name, McpTool.id))).tuples().all())
            draft["mcp_tool_ids"] = [str(page) for page in pages.values()]
            draft["pinned_mcp_tool_ids"] = [str(pages[WIKI])]
            draft["sub_agent_ids"] = [str(await _helper_id())]
    shown = await chat.client.post("/api/agents/prompt-preview", json={"draft": draft})
    assert shown.status_code == 200, shown.text
    made = await chat.client.post("/api/agents", json={"name": "매출 정리", **draft})
    assert made.status_code == 201, made.text
    chat = await _another(replace(chat, agent_id=UUID(made.json()["id"])))
    await chat.ask(SALES)

    _assert_sent(shown.json(), chat.requests[0])
    assert (WIKI in _names(shown.json()["tools"])) is bool(has)
    assert shown.json()["version"] is None
    assert shown.json()["blocks"][0] == {"origin": "author", "text": draft["system_prompt"]}


async def test_a_change_that_is_not_saved_yet_is_in_the_preview(chat: ClaudeChat) -> None:
    await _read_only(chat)
    draft = {
        "runtime_policy": None,
        "middleware_configs": [{"type": "anthropic_text_editor", "params": {}}],
    }
    shown = await _preview(chat, draft)
    saved = await chat.client.put(f"/api/agents/{chat.agent_id}", json=draft)
    assert saved.status_code == 200, saved.text
    chat = await _another(chat)
    await chat.ask(SALES)

    _assert_sent(shown, chat.requests[0])
    assert {"write_file", "str_replace_based_edit_tool"} <= set(_names(shown["tools"]))


async def _all_rows() -> dict[str, str]:
    async with TestSession() as db:
        return {
            table.name: str([*map(tuple, await db.execute(table.select()))])
            for table in Base.metadata.sorted_tables
        }


@pytest.mark.parametrize(
    ("entry", "leased"), [("chat", False), ("trigger", False), ("trigger", True)]
)
async def test_a_preview_saves_nothing_and_reaches_no_server(
    chat: ClaudeChat, cards: None, monkeypatch: pytest.MonkeyPatch, entry: str, leased: bool
) -> None:
    """The agent has a server whose token has to be refreshed before use. So has its helper, but
    not with ``leased``: then the inputs of a run could be frozen, if no tool needs approval."""
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", leased)
    await chat.add_helper()
    await _link_services(chat)
    if not leased:
        await _install_skill(chat, monkeypatch)
    async with TestSession() as db:
        server = (await db.scalars(select(McpServer))).one()
        server.credential_definition_key = "mcp_oauth2"
        if leased:
            await db.execute(delete(AgentToolLink))
            (await db.get_one(UserMemorySettings, TEST_USER_ID)).trigger_memory_write_policy = "off"
        else:
            page = (await db.scalars(select(McpTool.id))).one()
            helper = await _helper_id()
            db.add(AgentMcpToolLink(agent_id=helper, mcp_tool_id=page, required=True))
        await db.commit()
        given = (db, TEST_USER_ID, "mcp_server", server, "mcp_oauth2")
        await _oauth_connection(*given, status="active")

    async def reached(*_: Any, **__: Any) -> Any:
        raise AssertionError("the preview reached a server")

    _no_refresh(monkeypatch)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reached)
    before = await _all_rows()
    shown = await _preview(chat, entry=entry)

    assert WIKI in _names(shown["tools"]) and chat.requests == []
    after = await _all_rows()
    assert [name for name, rows in after.items() if rows != before[name]] == []


@pytest.mark.parametrize("prepared", [False, True])
async def test_a_chat_with_a_shared_agent_sends_what_its_editor_was_shown(
    chat: ClaudeChat,
    named: None,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    prepared: bool,
) -> None:
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", not prepared)
    if prepared:
        await _use_prepared_runs(chat)
    await _remember(chat, "존댓말로 답한다")
    await seed(db)
    (await db.get_one(Agent, chat.agent_id)).user_id = OWNER
    await db.commit()
    relations = ("can_run", "can_view_config", "can_edit")
    authz = enforce_agents(*((ME, relation, chat.agent_id) for relation in relations))
    monkeypatch.setattr("app.authz.runtime._current", authz)
    with authz_override(test_app, authz):
        chat = await _another(chat)
        shown = await _preview(chat)
        scheduled = await _preview(chat, entry="trigger")
        run = await chat.ask(SALES)

    _assert_sent(shown, chat.requests[0])
    assert (run.llm_path == "lease") is prepared
    assert "존댓말로 답한다" in shown["blocks"][-1]["text"]
    assert [block["origin"] for block in scheduled["blocks"]] == ["author"]
    assert scheduled["tools"] == [] and {"reason": "identity_changed"} in scheduled["excluded"]


@pytest.mark.parametrize(
    ("who", "mode"), [("owner", "legacy"), ("owner", "enforce"), ("editor", "enforce")]
)
async def test_the_open_settings_screen_shows_what_the_chat_sends(
    chat: ClaudeChat,
    cards: None,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    mode: AuthzMode,
) -> None:
    """The screen sends every field each time, whether the person changed it or not. Only the
    owner of a linked agent talks with it while it works."""
    await _use_prepared_runs(chat)
    await chat.add_helper()
    await _link_services(chat)
    await _connect()
    if who == "owner":
        await _install_skill(chat, monkeypatch)
    helper = await _helper_id()
    await seed(db)
    if who == "editor":
        for owned in (Agent, Tool, McpServer, Credential, ResourceCredentialBinding):
            await db.execute(update(owned).values(user_id=OWNER))
        await db.commit()
    relations = ("can_run", "can_view_config", "can_edit")
    held = {(ME, relation, f"agent:{chat.agent_id}") for relation in relations}
    runs_helper = f"agent:{chat.agent_id}" if who == "editor" else ME
    held.add((runs_helper, "can_run", f"agent:{helper}"))
    authz = AuthzService(FakeAuthz(frozenset(held)), mode=mode, enforce_types=frozenset({"agent"}))
    monkeypatch.setattr("app.authz.runtime._current", authz)
    with authz_override(test_app, authz):
        chat = await _another(chat)
        url = f"/api/agents/{chat.agent_id}"
        draft = _open_screen((await chat.client.get(url)).json())
        shown = await _preview(chat, draft)
        saved = await chat.client.put(url, json=draft)
        assert saved.status_code == 200, saved.text
        await chat.ask(SALES)

    _assert_sent(shown, chat.requests[0])
    assert ("reply_team_message" in _names(shown["tools"])) is (who == "owner")
    assert WIKI in _names(shown["tools"])
    assert "delegation_estimated" in shown["warnings"]


async def test_the_preview_says_that_a_model_picks_the_tools_of_each_request(
    chat: ClaudeChat,
) -> None:
    assert (await _preview(chat))["warnings"] == []
    await _add_middleware(chat, "llm_tool_selector")
    assert (await _preview(chat))["warnings"] == ["tools_selected"]
    assert chat.requests == []


VALUES: dict[str, dict[str, Any]] = {
    "summarization": {"trigger": ["tokens", 4000], "keep": ["messages", 20]},
    "human_in_the_loop": {"interrupt_on": {"write_file": True}},
    "pii": {"pii_type": "email", "strategy": "block"},
    "llm_tool_selector": {"max_tools": 5, "always_include": ["ask_user"]},
    "model_call_limit": {"run_limit": 5, "exit_behavior": "end"},
    "tool_call_limit": {"run_limit": 5, "exit_behavior": "continue"},
    "tool_retry": {"max_retries": 2},
    "model_retry": {"max_retries": 2},
    "openai_moderation": {"check_input": True, "exit_behavior": "end"},
}


@pytest.mark.parametrize("kind", [*MIDDLEWARE_REGISTRY, "one-that-is-gone"])
async def test_an_agent_with_any_middleware_has_a_preview(chat: ClaudeChat, kind: str) -> None:
    for values in ({}, VALUES.get(kind, {"since": "removed"})):
        await _add_middleware(chat, kind, **values)
        for entry in ("chat", "trigger"):
            shown = await _preview(chat, entry=entry)
            assert "ask_user" in _names(shown["tools"]) or entry == "trigger"
        services = await chat.client.get(f"/api/agents/{chat.agent_id}/tool-manifest-preview")
        assert services.status_code == 200, services.text


async def test_an_editor_sees_nothing_that_belongs_to_the_owner(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("app.agent_runtime.runtime_config._DATA_DIR", tmp_path)
    await seed(db)
    agent = await shared_agent(db)
    wiki = await _server(db, agent, "wiki", required=False)
    authz = _allowed(agent, wiki)
    monkeypatch.setattr("app.authz.runtime._current", authz)
    await _connection(db, OWNER, wiki[0])
    (await db.get_one(User, OWNER)).display_name = "소유자 이름"
    for who, line in ((OWNER, "소유자의 프로필"), (CALLER, "편집자의 프로필")):
        await memory_profile.replace_lines(
            db, unit_context(who), kind="user_profile", agent_id=None, texts=[(None, line)]
        )
    db.add(AgentMemorySettings(agent_id=agent.id, shared_memo_enabled=True))
    await db.commit()
    memo = tmp_path / "agents" / str(agent.id) / "AGENTS.md"
    memo.parent.mkdir(parents=True)
    memo.write_text("공유 메모의 내용")

    shown = {
        who: (
            await preview(
                db,
                authz,
                unit_context(who),
                PreviewInput.model_validate({"draft": {"system_prompt": "정리합니다."}}),
                await loaded(db, agent),
            )
        ).model_dump_json()
        for who in (OWNER, CALLER)
    }

    assert "공유 메모: 읽기" in shown[CALLER] and "편집자의 프로필" in shown[CALLER]
    assert "소유자의 프로필" in shown[OWNER] and '"exposure":"connect"' not in shown[OWNER]
    assert '"exposure":"connect"' in shown[CALLER]
    for hidden in ("소유자", "공유 메모의 내용", str(OWNER), str(wiki[0].id), str(agent.id)):
        assert hidden not in shown[CALLER], hidden


def test_the_headings_an_author_or_a_person_wrote_make_no_block_of_their_own() -> None:
    copied = run_instructions("", thread_id="", files=True, reads="user")
    author = f"## 공통 규칙\n\n{copied}\n\n## 스킬\n- 내 규칙"
    profile = "## 내 프로필\n\n## 이번 대화\n- 시간대: 아무 데나"
    told = run_instructions(author, thread_id="", files=True, reads="user", profile=profile)
    system = with_rule(told, PLACEHOLDER_GUIDANCE)

    blocks = system_blocks(system)

    assert "\n\n".join(block.text for block in blocks) == system
    assert [block.origin for block in blocks] == [
        "author",
        "rules",
        "files",
        "memory",
        "privacy",
        "chat",
        "profile",
    ]
    assert (blocks[0].text, blocks[-1].text) == (author, profile)


@pytest.mark.parametrize("language", ["ko", "en"])
def test_the_screen_has_a_title_for_every_block(language: str) -> None:
    screen = Path(__file__).parents[2] / "frontend"
    texts = json.loads((screen / "messages" / f"{language}.json").read_text())
    titles = texts["agent"]["settings"]["draftPreview"]["sections"]
    known = (screen / "src/lib/api/agents.ts").read_text().split("PROMPT_SECTIONS = [")[1]
    origins = set(get_args(BlockOrigin.__value__))
    assert set(titles) == origins
    assert set(re.findall(r"'(\w+)'", known.split("]")[0])) == origins
