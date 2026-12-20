import json
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.agent_runtime.moldy_platform import NAME, PlatformRead, ReadRequest, tool
from app.agent_runtime.prepared_run_input_policy import PreparedRunUnsupportedError
from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner, run_fence_scope
from app.exceptions import AppError
from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.organization import Organization
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.moldy_platform import read
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


async def test_only_main_root_can_request_live_lookups():
    def build(**kwargs):
        return prepared_tool_set(
            [], create_tool=lambda _: None, allow_mcp=False, stored_policy=False, **kwargs
        )

    assert NAME not in build().names
    enabled = build(main_read=read)
    lookup = next(t for t in enabled.tools if t.name == NAME)
    assert type(lookup) is PlatformRead
    assert next(o for o in enabled.origins if o.name == NAME).resource_arg == "__moldy_main"
    with pytest.raises(PreparedRunUnsupportedError):
        build(main_read=read, subject="child")
    with pytest.raises(ValidationError):
        await lookup.ainvoke({"kind": "usage", "tenant_id": str(uuid4())})
    with pytest.raises(AppError):
        await lookup.ainvoke({"kind": "usage"})


async def test_live_platform_reads_pinned_main_and_rechecks_visibility(db, main_run, configured):
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    assert parent.metadata_json[NAME] == main_run["main"]
    with pytest.raises(AppError):
        await read(db, parent, ReadRequest(kind="usage"))
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="check",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-read")
    org = await db.get_one(Organization, TEST_ORG_ID)
    visible = Agent(
        user_id=TEST_USER_ID,
        org_id=org.id,
        tenant_id=org.tenant_id,
        name="테스트",
        model_id=configured,
        system_prompt="private prompt",
    )
    db.add(visible)
    await db.commit()
    fence = claim_run_owner(run, "moldy-eg-e-read")
    await db.commit()
    with run_fence_scope(fence):
        result = json.loads(await tool(read).ainvoke({"kind": "agent", "query": "테스트"}))
        assert result["reference_only"] and result["items"][0]["name"] == "테스트"
        claim_run_owner(run, "moldy-eg-e-new")
        await db.commit()
        with pytest.raises(RunOwnershipLost):
            await tool(read).ainvoke({"kind": "agent"})
    agents = await read(db, run, ReadRequest(kind="agent"))
    assert [item["name"] for item in agents["items"]] == ["테스트"]
    assert "private prompt" not in str(agents)
    usage = await read(db, run, ReadRequest(kind="usage"))
    assert "org_id" not in usage["usage"]
    assert (await read(db, run, ReadRequest(kind="approvals")))["pending"] == 0
    assert not (await read(db, run, ReadRequest(kind="running")))["items"]
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    with pytest.raises(AppError):
        await read(db, run, ReadRequest(kind="usage"))
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert await read(db, run, ReadRequest(kind="usage")) == usage
    run.metadata_json = {NAME: {**main_run["main"], "context_revision": 19}}
    with pytest.raises(AppError):
        await read(db, run, ReadRequest(kind="usage"))


def root_tools(*, policy=None, current=True, main=True):
    return prepared_tool_set(
        [],
        create_tool=lambda _: None,
        allow_mcp=False,
        stored_policy=True,
        main_read=read if main else None,
        main_tools=current,
        company_policy=policy,
    )


async def test_main_public_tools_scoped_and_policy_aware():
    from app.guardrails.tool_risk import ToolPolicy, ToolRiskPolicy

    names = {"web_search", "web_scraper"}
    assert not names.intersection(root_tools(main=False).names)
    assert not names.intersection(root_tools(current=False).names)
    enabled = root_tools()
    assert names.union({"current_datetime", "resolve_relative_date"}) <= set(enabled.names)
    assert {origin.key for origin in enabled.origins if origin.name in names} == {
        "builtin:web_search",
        "builtin:web_scraper",
    }
    restricted = root_tools(
        policy=ToolRiskPolicy(actions={}, tools={"builtin:web_search": ToolPolicy(enabled=False)})
    )
    assert "web_search" not in restricted.names and "web_scraper" in restricted.names
    assert not names.intersection(
        root_tools(policy=ToolRiskPolicy(actions={"read_only": "block"})).names
    )


async def test_main_public_search_and_page_keep_url_and_read_time(monkeypatch):
    from datetime import UTC, datetime

    import httpx
    from langchain_community.utilities.duckduckgo_search import DuckDuckGoSearchAPIWrapper

    from app.agent_runtime import tool_factory, url_guard

    url = "https://example.org/report"
    start = datetime.now(UTC)
    tools = {t.name: t for t in root_tools().tools}

    def results(self, query, max_results, source):
        assert query == "forecast"
        return [{"link": url, "snippet": "37.6"}, {"link": url + "?access_token=omit"}]

    monkeypatch.setattr(DuckDuckGoSearchAPIWrapper, "results", results)
    search = await tools["web_search"].ainvoke({"query": "forecast"})
    assert url in search and "37.6" in search and "access_token" not in search

    async def resolve(*args, **kwargs):
        return ["93.184.216.34"]

    monkeypatch.setattr(url_guard, "_resolve_host", resolve)
    calls = []

    def respond(req):
        calls.append(str(req.url))
        if req.url.path == "/report":
            return httpx.Response(302, headers={"Location": "/latest"})
        return httpx.Response(200, text="<main>Measured 37.6</main>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: client)
        tool = tools["web_scraper"]
        page = await tool.ainvoke({"url": url})
        assert "https://example.org/latest" in page and "Measured 37.6" in page
        assert "Error:" in await tool.ainvoke({"url": url + "?access_token=omit"})
        assert calls == [url, "https://example.org/latest"]
    for result in (search, page):
        assert (
            start
            <= datetime.fromisoformat(result.splitlines()[0].removeprefix("retrieved_at="))
            <= datetime.now(UTC)
        )


@pytest.mark.parametrize("legacy", [False, True])
async def test_resume_preserves_main_tool_version(db, main_run, legacy):
    from app.services.moldy_context import pin_main_read

    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    assert parent.metadata_json["moldy_main_tools_v1"] is True
    if legacy:
        parent.metadata_json = {NAME: main_run["main"]}
    resume = ConversationRun(
        source="resume", conversation_id=parent.conversation_id, parent_run_id=parent.id
    )
    await pin_main_read(db, unit_context(TEST_USER_ID), resume)
    assert resume.metadata_json is not None
    assert resume.metadata_json["moldy_main_tools_v1"] is (not legacy)
    assert resume.metadata_json[NAME] == main_run["main"]


def test_decision_lookup_distinguishes_exact_search_from_usage_and_explicit_dates():
    from langchain_core.utils.function_calling import convert_to_openai_tool

    from app.agent_runtime.moldy_platform import reference_result

    props = convert_to_openai_tool(tool(read))["function"]["parameters"]["properties"]
    assert "decisions" in props["kind"]["description"]
    assert "keyword" in props["query"]["description"]
    assert "null" in props["as_of"]["description"] and "null" in props["since"]["description"]
    latest = ReadRequest(kind="decisions", query="솔빛")
    assert latest.as_of is latest.since is latest.cursor is None
    empty = reference_result(latest, {"items": []})
    assert empty["reference_only"] and empty["items"] == []
    assert "entity" in empty["search_hint"] and "솔빛" not in empty["search_hint"]
    for request, result in [
        (latest, {"items": [{"message_id": "proven", "current": True}]}),
        (latest, {"unavailable": True}),
        (ReadRequest(kind="usage"), {"items": []}),
        (ReadRequest(kind="decisions", cursor="second"), {"items": []}),
    ]:
        assert reference_result(request, result) == {"reference_only": True, **result}


def test_agent_search_requests_clarification_without_echoing_inputs() -> None:
    from app.agent_runtime.moldy_platform import reference_result

    search = ReadRequest(kind="agent", query="private phrase")
    choices = [{"name": "first private alias"}, {"name": "second private alias"}]
    empty = reference_result(search, {"items": []})
    assert empty["items"] == [] and empty["reference_only"]
    assert "question" in empty["search_hint"]
    assert search.query not in empty["search_hint"]
    for result in ({"items": choices}, {"items": choices[:1], "more": True}):
        answer = reference_result(search, result)
        hint = answer.pop("search_hint")
        assert answer == {"reference_only": True, **result}
        assert "question" in hint and "links" in hint and "Do not choose" in hint
        assert "[name](url)" in hint and "private" not in hint

    for request, result in [
        (search, {"items": choices[:1], "more": False}),
        (search, {"explicit": True, "items": choices}),
        (search, {"unavailable": True}),
        (ReadRequest(kind="agent", cursor="second"), {"items": []}),
        (ReadRequest(kind="room"), {"items": choices}),
    ]:
        assert reference_result(request, result) == {"reference_only": True, **result}


async def test_recent_sessions_use_real_run_times_and_private_titles(db, main_run, configured):
    from datetime import UTC, datetime, timedelta

    from app.feature_settings import CHAT_PAST_CONVERSATIONS
    from app.models.conversation import Conversation
    from app.models.organization import Tenant

    org = await db.get_one(Organization, TEST_ORG_ID)
    tenant = await db.get_one(Tenant, org.tenant_id)
    for obj in (org, tenant):
        obj.settings = with_feature(obj.settings, CHAT_PAST_CONVERSATIONS, True)
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="recent",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-recent")
    scope = {"user_id": TEST_USER_ID, "org_id": org.id, "tenant_id": org.tenant_id}
    agents = [
        Agent(**scope, name=f"Fleet {i}", model_id=configured, system_prompt="hidden")
        for i in range(2)
    ]
    db.add_all(agents)
    await db.flush()
    when = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=5)
    sessions = []
    for i in range(9):
        a = agents[i % 2]
        c = Conversation(
            **scope,
            last_activity_at=when,
            agent_id=a.id,
            agent_name_snapshot=a.name,
            source="ui" if i < 8 else "independent_job",
            title=f"대화 {i}",
        )
        db.add(c)
        await db.flush()
        sessions.append(c)
        for minutes in [1, 14] if i == 1 else [6 if i == 7 else i]:
            db.add(
                ConversationRun(
                    **scope,
                    agent_id=a.id,
                    conversation_id=c.id,
                    source="chat",
                    status="completed",
                    run_source="CHAT",
                    input_preview="private body",
                    started_at=when + timedelta(minutes=minutes),
                )
            )
    await db.commit()
    request = ReadRequest(kind="recent_sessions")
    first = await read(db, run, request)
    by_title = ReadRequest(kind="conversation", query="대화 1")
    lookup = await read(db, run, by_title)
    assert lookup["items"] == [
        {
            "kind": "conversation",
            "name": "대화 1",
            "url": f"/agents/{agents[1].id}/conversations/{sessions[1].id}",
            "agent_name": "Fleet 1",
            "agent_url": f"/agents/{agents[1].id}",
        }
    ]
    assert "private body" not in str(lookup) and "hidden" not in str(lookup)

    async def no_agents(*args, **kwargs):
        return []

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.services.agent_access_views.search_entries", no_agents)
        limited = await read(db, run, by_title)
        assert limited["items"] == [
            {k: v for k, v in lookup["items"][0].items() if not k.startswith("agent_")}
        ]
    assert first["more"]
    assert "private body" not in str(first)
    expected = [
        sessions[1],
        *sorted(sessions[6:8], key=lambda c: c.id, reverse=True),
        sessions[5],
        sessions[4],
    ]
    assert [row["url"] for row in first["items"]] == [
        f"/agents/{c.agent_id}/conversations/{c.id}" for c in expected
    ]
    assert [row["title"] for row in first["items"]] == [c.title for c in expected]
    assert (
        first["items"][0]["started_at"]
        == (when + timedelta(minutes=14)).replace(tzinfo=UTC).isoformat()
    )
    from app.services.moldy_recent import recent_sessions

    chosen = await recent_sessions(
        db, unit_context(TEST_USER_ID), run, [{"id": str(agents[0].id), "kind": "agent"}]
    )
    assert [item["title"] for item in chosen["items"]] == [sessions[i].title for i in (6, 4, 2, 0)]
    sessions[0].title = "최신으로 보이는 과거 제목"
    await db.commit()
    assert await read(db, run, request) == first
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    assert await read(db, run, request) == {"unavailable": True}
    assert (await read(db, run, by_title))["items"] == []
