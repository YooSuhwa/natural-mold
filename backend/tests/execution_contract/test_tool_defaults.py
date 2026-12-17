"""Feature availability never supplies provider permission or consent."""

import json

import pytest

from app.agent_runtime.basic_tools import basic_tools_scope
from app.agent_runtime.tool_factory import create_builtin_tool
from app.config import _settings_from_env_file, settings
from app.feature_settings import CHAT_EXECUTION_CONTRACT, with_feature
from app.models.organization import Organization, Tenant
from app.services import conversation_run_queue_service as queue
from app.services.search_readiness import readiness
from tests.execution_contract.test_chat import CTX, submit
from tests.integration._seed import seed_conversation_with_agent


@pytest.fixture(
    params=[
        pytest.param({"kind": "personal"}, id="personal"),
        pytest.param({"kind": "company"}, id="company"),
        pytest.param({"kind": "company", "feature_defaults": "legacy"}, id="legacy-company"),
    ]
)
def workspace(request):
    return request.param


def test_tool_defaults_and_explicit_stops(monkeypatch):
    switches = (
        "basic_tools_v2",
        "research_company_keys",
        "research_tavily_enabled",
        "tool_connection_card_enabled",
        "tool_connection_wait_enabled",
        "tool_connection_runtime_enabled",
        "tool_manifest_prompt_enabled",
        "document_range_tools",
    )
    for flag in (*switches, "calculator_disabled", "tool_installation_v2"):
        monkeypatch.delenv(flag.upper(), raising=False)
    defaults = _settings_from_env_file(None)
    assert not defaults.calculator_disabled
    assert not defaults.tool_installation_v2
    for flag in switches:
        assert getattr(defaults, flag) is True, flag
        monkeypatch.setenv(flag.upper(), "false")
    monkeypatch.setenv("CALCULATOR_DISABLED", "true")
    stopped = _settings_from_env_file(None)
    assert stopped.calculator_disabled
    for flag in switches:
        assert getattr(stopped, flag) is False, flag


@pytest.mark.parametrize("legacy", [False, True])
async def test_inputs_keep_accepted_tool_versions(db, monkeypatch, workspace, legacy):
    cid = await seed_conversation_with_agent()
    tenant = await db.get_one(Tenant, CTX.tenant_id)
    tenant.settings = {**tenant.settings, **workspace}
    await db.commit()
    if legacy:
        monkeypatch.setattr(settings, "basic_tools_v2", False)
        monkeypatch.setattr(settings, "research_company_keys", False)
    await submit(db, cid)
    await db.commit()
    monkeypatch.setattr(settings, "basic_tools_v2", legacy)
    monkeypatch.setattr(settings, "research_company_keys", legacy)
    claimed = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed
    metadata = claimed.run.metadata_json or {}
    assert metadata.get("search_version", 1) == (1 if legacy else 2)
    with basic_tools_scope(metadata):
        date = create_builtin_tool("builtin:resolve_relative_date")
        assert date and ("reference_date" in date.args) is legacy
        calculator = create_builtin_tool("builtin:calculator")
        if legacy:
            assert calculator is None
        else:
            assert calculator
            response = await calculator.ainvoke({"expression": "0.1+0.2"})
            assert json.loads(response) == {"result": "0.3"}


async def test_missing_policy_key_and_restrictions_are_distinct(db, monkeypatch, workspace):
    await seed_conversation_with_agent()
    tenant = await db.get_one(Tenant, CTX.tenant_id)
    tenant.settings = {**tenant.settings, **workspace}
    org = await db.get_one(Organization, CTX.org_id)
    await db.flush()
    initial = await readiness(db, org)
    assert initial.remaining == 0
    assert {item.reason for item in initial.providers.values()} == {"policy_required"}
    org.settings = {
        **org.settings,
        "research_search": {"providers": [], "monthly_attempt_limit": 0},
    }
    assert (await readiness(db, org)).providers["tavily"].reason == "disabled"
    org.settings = {
        **org.settings,
        "research_search": {
            "providers": ["tavily", "searxng"],
            "monthly_attempt_limit": 2,
            "searxng_endpoint": "https://approved.example/search",
        },
    }
    await db.flush()
    state = await readiness(db, org)
    assert state.providers["tavily"].reason == "not_configured"
    assert state.providers["searxng"].ready
    tenant.settings = {**tenant.settings, "search_credentials": {"tavily": {"mode": "disabled"}}}
    await db.flush()
    assert (await readiness(db, org)).providers["tavily"].reason == "company_disabled"
    monkeypatch.setattr(settings, "research_tavily_enabled", False)
    state = await readiness(db, org)
    assert state.providers["tavily"].reason == "stopped" and state.providers["searxng"].ready
    for owner in (tenant, org):
        owner.settings = with_feature(owner.settings, CHAT_EXECUTION_CONTRACT, False)
        await db.flush()
        denied = (await readiness(db, org)).providers["searxng"]
        assert not denied.ready and denied.reason == "contract_disabled"
        owner.settings = with_feature(owner.settings, CHAT_EXECUTION_CONTRACT, None)
        await db.flush()
        assert (await readiness(db, org)).providers["searxng"].ready


@pytest.mark.parametrize("mode", ["off", "observe"])
async def test_enabling_default_search_does_not_promote_a_pending_native_input(
    db, monkeypatch, mode
):
    cid = await seed_conversation_with_agent()
    monkeypatch.setattr(settings, "execution_contract_mode", mode)
    pending = await submit(db, cid)
    await db.commit()
    assert pending.execution_request_id is None
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    claimed = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed
    metadata = claimed.run.metadata_json or {}
    assert "search_version" not in metadata
    assert "basic_tools_v2" not in metadata
    assert not claimed.run.execution_contract_version
    second = await submit(db, cid, key="new-input")
    assert second.execution_request_id is not None


async def test_resetting_execution_defaults_never_grants_web_or_links_tools(db, workspace):
    from sqlalchemy import select

    from app.models.conversation import Conversation
    from app.models.mcp_tool import AgentMcpToolLink
    from app.models.tool import AgentToolLink, Tool
    from app.services.orgs.research_search import stored_search_policy, web_view

    cid = await seed_conversation_with_agent()
    agent = (await db.get_one(Conversation, cid)).agent_id
    tenant = await db.get_one(Tenant, CTX.tenant_id)
    tenant.settings = {**tenant.settings, **workspace}
    org = await db.get_one(Organization, CTX.org_id)
    saved = Tool(
        tenant_id=tenant.id,
        org_id=org.id,
        user_id=CTX.user_id,
        definition_key="research_search",
        name="Existing search",
        parameters={},
    )
    db.add(saved)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent, tool_id=saved.id))
    await db.commit()

    for index, value in enumerate((False, True, None)):
        for owner in (tenant, org):
            owner.settings = with_feature(owner.settings, CHAT_EXECUTION_CONTRACT, value)
        await db.commit()
        item = await submit(db, cid, key=f"reset-{index}")
        await db.commit()
        assert (item.execution_request_id is not None) == (value is not False)
        await db.refresh(org)
        web = web_view(org).policy
        assert not web.general_search_enabled and not web.fetch_enabled
        assert web.monthly_fetch_limit == 0
        assert stored_search_policy(org) is None
        state = await readiness(db, org)
        assert state.remaining == 0 and not any(p.ready for p in state.providers.values())
        links = select(AgentToolLink.tool_id).where(AgentToolLink.agent_id == agent)
        assert (await db.scalars(links)).all() == [saved.id]
        assert (
            await db.scalar(select(AgentMcpToolLink).where(AgentMcpToolLink.agent_id == agent))
            is None
        )
