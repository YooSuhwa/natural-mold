"""The catalog is built from the approved, attached tools of this invocation."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.runtime.connection_guard_order import (
    ApprovalStepSlot,
    GuardedApprovalMiddleware,
)
from app.config import settings
from app.tools.keys import attach_tool_ref, ref_from_config
from tests.authz.d04_support import add_server, add_tool, seed_scope
from tests.conftest import seed_agent
from tests.tool_gateway.test_tool_search import ASK, NAME, _call, _Script, _tool


def _entry(name, ran, *, pinned=False):
    tool = _tool(name, "Create the requested entry in the selected repository.", ran)
    config = {
        "definition_key": "mcp",
        "mcp_server_id": str(uuid4()),
        "mcp_tool_id": str(uuid4()),
        "mcp_server_name": "github",
        "search_text": "이슈를 등록합니다." if name == NAME else "등록된 항목을 다룹니다.",
        "pinned": pinned,
    }
    return attach_tool_ref(tool, ref_from_config(config, name=name))


async def test_pin_round_trip_rejects_ids_outside_the_attachments(db, client):
    await seed_scope(db)
    _user, model, _agent = await seed_agent(db)
    tool = await add_tool(db)
    _, remote = await add_server(db)
    body = {
        "name": "회의 도구",
        "system_prompt": "회의를 준비합니다.",
        "model_id": str(model.id),
        "tool_ids": [str(tool.id)],
        "mcp_tool_ids": [str(remote.id)],
        "pinned_tool_ids": [str(tool.id)],
        "pinned_mcp_tool_ids": [str(remote.id)],
    }
    created = await client.post("/api/agents", json=body)
    assert created.status_code in (200, 201), created.text
    path = f"/api/agents/{created.json()['id']}"
    for field in ("tools", "mcp_tools"):
        assert created.json()[field][0]["pinned"] is True
    before = await client.put(path, json={"name": "다른 이름"})
    assert before.status_code == 200
    assert before.json()["tools"][0]["pinned"] is True
    invalid = await client.put(path, json={"pinned_tool_ids": [str(uuid4())]})
    assert invalid.status_code == 400
    saved = await client.put(path, json={"pinned_mcp_tool_ids": []})
    assert saved.status_code == 200
    assert saved.json()["tools"][0]["pinned"] is True
    assert not saved.json()["mcp_tools"][0].get("pinned")
    assert (await client.get(path)).json()["tools"][0]["pinned"] is True


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_400_tools_show_a_small_first_request_and_approve_the_real_name(decision):
    from app.agent_runtime.middleware_registry import with_tool_search

    ran = []
    tools = [_entry(f"entry_{n}", ran) for n in range(397)]
    tools.extend(
        [_entry(NAME, ran), _entry("shown", ran, pinned=True), _tool("read_file", "Read file", ran)]
    )
    assert count_tokens_approximately([], tools=list(tools)) > 10_000
    meta = tools[-3].metadata
    assert meta is not None
    assert meta["server_name"] == "github"
    assert meta["search_text"] == "이슈를 등록합니다."
    offered = []
    model = _Script(
        offered=offered,
        steps=[
            _call("tool_search", "search-1", query=NAME),
            _call("call_tool", "dispatch-1", name=NAME, arguments={"title": "로그인"}),
            AIMessage("완료"),
        ],
    )
    middleware = with_tool_search(
        model,
        tools,
        [
            GuardedApprovalMiddleware(
                interrupt_on={NAME: {"allowed_decisions": ["approve", "reject"]}}
            ),
            ApprovalStepSlot(),
        ],
    )
    graph = create_agent(model, tools=tools, middleware=middleware, checkpointer=InMemorySaver())
    config: Any = {"configurable": {"thread_id": str(uuid4())}}
    state = await graph.ainvoke({"messages": [HumanMessage(ASK)]}, config, durability="sync")
    [action] = state["__interrupt__"][0].value["action_requests"]
    assert (action["name"], action["args"]) == (NAME, {"title": "로그인"})
    assert not ran
    first = set(offered[0])
    assert first == {"shown", "read_file", "tool_search", "call_tool"}
    registered = [*tools, *(tool for layer in middleware for tool in getattr(layer, "tools", ()))]
    shown = [tool for tool in registered if tool.name in first]
    assert {tool.name for tool in shown} == first
    assert count_tokens_approximately([], tools=shown) <= 10_000
    await graph.ainvoke(
        Command(resume={"decisions": [{"type": decision}]}), config, durability="sync"
    )
    assert ran == ([NAME] if decision == "approve" else [])
    assert len(offered) == 3 and all(set(names) == first for names in offered)


async def test_disabled_search_keeps_every_tool(monkeypatch):
    from app.agent_runtime.middleware_registry import with_tool_search

    tools = [_entry(f"entry_{i}", []) for i in range(10)]
    large = SimpleNamespace(profile={"max_input_tokens": 200_000})
    small = SimpleNamespace(profile={"max_input_tokens": 1_000})
    assert not with_tool_search(large, tools, [])
    assert with_tool_search(small, tools, [])
    monkeypatch.setattr(settings, "tool_search_enabled", False)
    assert not with_tool_search(small, tools, [])


async def test_exact_limit_and_provider_metadata_keep_the_registered_tools_separate():
    from app.tool_gateway.catalog import selected_catalog
    from app.tools.keys import ToolRef

    key = "provider:mock:calendar:invite"
    provider = _tool("calendar_invite", "Invite guests", [], "일정에 초대합니다.", "calendar")
    attach_tool_ref(provider, ToolRef(key, "invite"))
    pinned = _entry("pinned", [], pinned=True)
    attached = [provider, pinned]
    cost = count_tokens_approximately([], tools=list(attached))
    model = SimpleNamespace(profile={"max_input_tokens": 10 * cost})
    assert selected_catalog(model, attached) is None
    model.profile["max_input_tokens"] -= 1
    catalog = selected_catalog(model, attached)
    assert catalog is not None
    assert provider.metadata and provider.metadata["server_name"] == "calendar"
    assert provider.metadata["search_text"] == "일정에 초대합니다."
    assert catalog.unpinned == {"calendar_invite"}


@pytest.mark.parametrize("profile", [{"max_input_tokens": 200_000}, None], ids=["large", "unknown"])
async def test_search_starts_above_ten_thousand_tokens_for_a_large_or_unknown_context(
    monkeypatch, profile
):
    from app.tool_gateway import catalog

    model = SimpleNamespace(profile=profile)
    tools = [_entry("lookup", []), _entry("pinned", [], pinned=True)]
    estimate = Mock(return_value=10_000)
    monkeypatch.setattr(catalog, "count_tokens_approximately", estimate)
    assert catalog.selected_catalog(model, tools) is None
    estimate.return_value = 10_001
    selected = catalog.selected_catalog(model, tools)
    assert selected is not None
    assert selected.unpinned == {"lookup"}


async def test_runtime_builder_preserves_dispatch_until_an_explicit_approval(monkeypatch):
    import httpx

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.agent_runtime.tool_factory import create_tool_for_runtime

    marker = "lookup_library_book"
    names = [marker, *(f"library_catalog_{i:03}" for i in range(1, 400))]
    tools = []

    async def unexpected(request):
        pytest.fail("The HTTP tool ran before approval")

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as mock:
        monkeypatch.setattr("app.agent_runtime.tool_factory.get_tool_http_client", lambda: mock)
        for name in names:
            tool = create_tool_for_runtime(
                {
                    "name": name,
                    "call_name": name,
                    "definition_key": "http_request",
                    "tool_id": str(uuid4()),
                    "pinned": name == "library_catalog_001",
                    "description": (
                        "Check library book availability. 도서관 대출 가능 도서를 확인합니다."
                        if name == marker
                        else "Read a catalog of periodicals by collection and volume number."
                    ),
                    "parameters": {"url": "https://example.test/library", "method": "GET"},
                }
            )
            assert tool is not None
            tools.append(tool)
        model = E2EScriptedChatModel(slow_stream_delay_seconds=0)
        graph = build_agent(
            model,
            tools,
            "도서관 대출 현황을 조회합니다.",
            interrupt_on={marker: True},
            checkpointer=InMemorySaver(),
        )
        state = await graph.ainvoke(
            {"messages": [HumanMessage("도서관의 대출 가능 도서를 검색해서 알려줘")]},
            {"configurable": {"thread_id": str(uuid4())}},
            durability="sync",
        )
    assert state.get("__interrupt__"), [
        (m.type, getattr(m, "name", None), str(m.content)[:220]) for m in state["messages"]
    ]
    [action] = state["__interrupt__"][0].value["action_requests"]
    assert action["name"] == marker


@pytest.mark.parametrize(
    ("key", "registered"),
    [
        ("tool:library", True),
        ("mcp:library", True),
        ("provider:catalog:reader:book", True),
        ("builtin:library", False),
        ("", False),
    ],
)
def test_registered_call_name_is_marked_on_public_chat_and_inbox_reviews(key, registered):
    from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
    from app.approvals.service import _view
    from app.schemas.approval import ApprovalAction

    action = {
        "name": "lookup_library_book",
        "args": {},
        "tool_label": "도서 찾기",
        "account_label": "독서 모임 계정",
        "registered_tool": True,
    }
    config = {"action_name": action["name"], "allowed_decisions": ["approve", "reject"]}
    if key:
        config["approval_target"] = {
            "resource_key": key,
            "definition_fingerprint": "a" * 64,
            "connection_ref": "private id",
        }
    payload = {"action_requests": [action], "review_configs": [config]}
    public = interrupt_fields(payload)["metadata"]["moldy"]["action_requests"][0]
    inbox = ApprovalAction.model_validate(_view(payload, [])[0]).model_dump()
    for output in [public, inbox]:
        assert output.get("registered_tool", False) is registered
        assert "private id" not in str(output)
        if registered:
            assert output["name"] == action["name"]
            assert output["tool_label"] == "도서 찾기"
            assert output["account_label"] == "독서 모임 계정"
    masked = ApprovalAction.model_validate(_view(payload, None)[0]).model_dump()
    assert action["name"] not in str(masked) and action["tool_label"] not in str(masked)
    assert "registered_tool" not in masked


async def test_lease_search_keeps_the_real_external_permit_and_local_catalog_separate(
    db, tmp_path, monkeypatch
):
    from app.agent_runtime.runtime_hydration_guard import post_marker_execution
    from app.agent_runtime.tool_access_policy import ToolOrigin
    from app.services import agent_execution_runtime
    from app.tools.keys import ref_of
    from tests.authz import prepared_materialization_testkit as kit

    registry = kit.fresh_registry(monkeypatch)
    queued = await kit.queued_run(db)
    ran = []
    tools = [_entry(f"entry_{n}", ran) for n in range(399)] + [_entry(NAME, ran)]
    factory = kit.ScriptedFactory(
        {
            "root": [
                _call("tool_search", "find", query=NAME),
                _call("call_tool", "pick", name=NAME, arguments={"title": "로그인"}),
                AIMessage("완료"),
            ]
        }
    )
    prepared = kit.inputs(
        tmp_path,
        thread_id=str(queued.graph.conversation_ids[0]),
        messages=(HumanMessage(ASK),),
        tools=tuple(tools),
        tool_origins=tuple(ToolOrigin(t.name, "mcp", ref_of(t).key) for t in tools),
    )

    async def schedule(_lease):
        assert not ran

    lease = await agent_execution_runtime.materialize_prepared_execution(
        queued.request,
        prepare_inputs=kit.resolver(prepared),
        schedule=schedule,
        seams=kit.seams(factory),
    )
    try:
        for owner in ("root", "root/general-purpose"):
            assert lease.tool_access[f"{owner}/tool_search"] == "snapshot_safe"
            assert lease.tool_access[f"{owner}/call_tool"] == "snapshot_safe"
            assert lease.tool_access[f"{owner}/{NAME}"] == "resolved_external"
        with post_marker_execution(str(queued.run_id)):
            result = await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
        messages = [m for m in result["messages"] if isinstance(m, ToolMessage)]
        assert [(m.name, m.status) for m in messages] == [
            ("tool_search", "success"),
            (NAME, "success"),
        ]
        assert NAME in messages[0].text and ran == [NAME]
    finally:
        await registry.terminalize(queued.run_id)


def test_manifest_lists_pins_without_repeating_the_searchable_catalog(monkeypatch):
    from app.agent_runtime.tool_manifest import build_services_prompt, build_tool_manifest_prompt

    names = ["show_me", *(f"searchable_{n}" for n in range(399))]
    tools = [_entry(name, [], pinned=name == "show_me") for name in names]
    configs = [
        {
            "name": name,
            "call_name": name,
            "definition_key": "http_request",
            "tool_id": str(uuid4()),
        }
        for name in names
    ]
    manifest = build_tool_manifest_prompt(configs, tools)
    assert "show_me" in manifest and "searchable_0" not in manifest
    assert "tool_search" in manifest
    assert build_services_prompt(configs, tools) == (
        "## 연결한 서비스\n"
        "- 목록에 없는 기능은 tool_search에 영문으로 검색하고, 찾은 뒤 call_tool로 실행합니다."
    )
    monkeypatch.setattr(settings, "tool_search_enabled", False)
    full = build_tool_manifest_prompt(configs, tools)
    assert "searchable_0" in full and "show_me" in full and "tool_search" not in full


async def test_scripted_reply_reads_the_dispatch_result_and_the_first_request_budget():
    from langchain_core.tools import StructuredTool

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.agent_runtime.middleware_registry import with_tool_search

    async def lookup():
        return "BOOK-731"

    target = StructuredTool.from_function(
        coroutine=lookup, name="lookup_library_book", description="Check library book availability"
    )
    attach_tool_ref(target, ref_from_config({"tool_id": str(uuid4())}, name=target.name))
    tools = [target, _entry("library_catalog_001", [], pinned=True)]
    tools.extend(_entry(f"item_{i}", []) for i in range(398))
    model = E2EScriptedChatModel(slow_stream_delay_seconds=0)
    graph = create_agent(
        model,
        tools=tools,
        middleware=with_tool_search(model, tools, []),
        checkpointer=InMemorySaver(),
    )
    result = await graph.ainvoke(
        {"messages": [HumanMessage("도서관의 대출 가능 도서를 검색해서 알려줘")]},
        {"configurable": {"thread_id": str(uuid4())}},
        durability="sync",
    )
    assert "BOOK-731" in result["messages"][-1].text


@pytest.mark.parametrize("heading", ["## 사용할 수 있는 도구", "## 연결한 서비스"])
@pytest.mark.parametrize("told", [True, False])
async def test_scripted_reply_reads_the_tool_list_of_the_first_instructions(heading, told):
    from langchain_core.messages import SystemMessage

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel

    tools = [_entry(name, []) for name in ("library_catalog_001", "tool_search", "call_tool")]
    model = E2EScriptedChatModel(slow_stream_delay_seconds=0).bind_tools(tools)
    line = "- lookup_library_book: 도서관" if told else "- library_catalog_001: 도서관"
    question = HumanMessage("도서관의 대출 가능 도서를 검색해서 알려줘")

    async def reply(instructions):
        return await model.ainvoke([SystemMessage(instructions), question])

    alone = await reply("도서를 찾습니다.\n\n## 기억\n- lookup_library_book")
    listed = await reply(f"도서를 찾습니다.\n\n{heading}\n{line}\n\n## 기억\n- 기억 규칙")

    assert alone.tool_calls[0]["name"] == "tool_search"
    if told:
        assert listed.text == "검색할 도구가 첫 요청의 지침에 표시됐습니다."
    else:
        [before, after] = [reply.tool_calls[0] for reply in (alone, listed)]
        assert after["name"] == "tool_search"
        assert int(str(after["id"]).split("-")[2]) > int(str(before["id"]).split("-")[2])


async def test_existing_stdio_link_is_identified_without_revealing_or_offering_the_command(
    db, client
):
    await seed_scope(db)
    _, model, _ = await seed_agent(db)
    server, remote = await add_server(db)
    created = await client.post(
        "/api/agents",
        json={
            "name": "이전 연결이 있는 에이전트",
            "system_prompt": "자료를 찾습니다.",
            "model_id": str(model.id),
            "mcp_tool_ids": [str(remote.id)],
        },
    )
    assert created.status_code in (200, 201), created.text
    assert "unsupported_stdio" not in created.json()["mcp_tools"][0]
    server.transport = "stdio"
    server.url = None
    server.command = "fixture-command"
    await db.commit()
    path = f"/api/agents/{created.json()['id']}"
    response = await client.get(path)
    assert response.status_code == 200, response.text
    [link] = response.json()["mcp_tools"]
    assert link["unsupported_stdio"] is True and link["id"] == str(remote.id)
    assert "fixture-command" not in response.text
    listed = await client.get("/api/mcp-servers/all-tools")
    assert listed.status_code == 200, listed.text
    assert all(row["id"] != str(remote.id) for row in listed.json())
