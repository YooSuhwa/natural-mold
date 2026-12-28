"""G-01: a skill whose declared tool no run of its agent supplies (plan 9, PR 27).

A declaration attaches nothing, so an agent that only has the Deep Research skill lost its
search: the model is told so (``skills.prompt``) and the person was not. Readiness names the
skill and the tool and offers the fix to whoever may make it. It is a notice: the agent is
``limited`` and every run still starts.
"""

import threading
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.mcp_tool_loader import planned_mcp_tools
from app.approvals.tool_grants import agent_tools
from app.authz.runtime import get_authz, legacy_service
from app.config import settings
from app.guardrails.policy import resolve_tool_risk
from app.guardrails.tool_risk import blocked_names
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.installation_plan import SkillToolRequirement
from app.models.mcp_tool import AgentMcpToolLink
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import Tool
from app.schemas.tool_requirements import Requirement
from app.services import readiness_cache, readiness_gate
from app.services.authorized_runtime import AuthorizedRuntime, prepare_authorized_runtime
from app.services.chat.trigger_blocked_tools import trigger_blocked_tools_for_agent_tree
from app.services.readiness_service import Readiness
from app.services.skill_requirements import requirement_version
from app.tools import wording
from app.tools.tiers import current_approval
from tests.authz.d04_support import add_server, add_tool
from tests.authz.e01_support import THIRD_USER_ID, add_agent, add_member, add_skill, seed
from tests.authz.f05_support import CALLER, OWNER, identity, loaded, shared_agent
from tests.authz.g01_support import AS_CALLER, assess, enforce, link_tool, results, runnable
from tests.authz.unit_scope_fixture import unit_context

pytestmark = pytest.mark.usefixtures("legacy_skill_policy")

SEARCH: list[Any] = ["research_search"]
INVENTORY: list[Any] = [{"key": "inventory", "definition_key": "http_request"}]
CALENDAR: list[Any] = [
    {"key": "calendar", "mcp": {"origin": "https://mcp.example.test", "tool": "srv-tool"}}
]


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> AsyncIterator[None]:
    await seed(db)
    await add_member(db, THIRD_USER_ID)
    readiness_cache.invalidate_all()
    yield
    readiness_cache.invalidate_all()


@pytest.fixture
def as_service(test_app: FastAPI) -> Any:
    def install(service: Any) -> None:
        test_app.dependency_overrides[get_authz] = lambda: service

    yield install
    test_app.dependency_overrides.pop(get_authz, None)


async def skilled(
    db: AsyncSession, agent: Agent, declared: list[Any], *, owner: UUID = CALLER
) -> Skill:
    skill = await add_skill(db, owner=owner, slug="deep-research")
    skill.execution_profile = {"tool_dependencies": declared}
    skill.current_revision_id = uuid4()
    db.add(AgentSkillLink(agent_id=agent.id, skill_id=skill.id))
    await db.commit()
    return skill


async def search_tool(
    db: AsyncSession, name: str, *, owner: UUID = CALLER, enabled: bool = True
) -> Tool:
    tool = await add_tool(db, owner=owner, name=name)
    tool.definition_key, tool.enabled = "research_search", enabled
    await db.commit()
    return tool


async def choose(
    db: AsyncSession, skill: Skill, key: str, kind: str, target: UUID
) -> SkillToolRequirement:
    """What saving the skill's screen writes: this tool answers this declaration."""
    context = unit_context(CALLER)
    row = Requirement.model_validate(
        {
            "logical_key": key,
            "kind": kind,
            "target_id": target,
            "required": True,
            "exposure": "skill",
            "operations": ["read"],
        }
    )
    assert skill.current_revision_id is not None
    saved = SkillToolRequirement(
        skill_revision_id=skill.current_revision_id,
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        definition_digest=await requirement_version(db, context, row),
        **row.model_dump(),
    )
    db.add(saved)
    await db.commit()
    return saved


async def turn_off(db: AsyncSession, how: str, key: str, level: str = "read_only") -> None:
    """The company switches ``key`` off, or blocks every tool of a ``level``."""
    tenant = await db.get_one(Tenant, unit_context(CALLER).tenant_id)
    if how == "level":
        guardrails = {"mode": "open", "tool_risk": {level: "block"}}
        tenant.settings = {**(tenant.settings or {}), "guardrails": guardrails}
    else:
        db.add(ResourcePolicy(tenant_id=tenant.id, resource_key=key, enabled=False))
    await db.commit()


def missing(readiness: Readiness) -> list[tuple[UUID, list[str]]]:
    return [(i.agent_id, i.missing_tools) for i in readiness.items if i.kind == "skill_tool"]


async def prepared(db: AsyncSession, agent: Agent) -> AuthorizedRuntime:
    return await prepare_authorized_runtime(
        await loaded(db, agent),
        path="chat",
        context=unit_context(CALLER),
        db=db,
        identity=identity(agent),
        authz=legacy_service(),
    )


async def supplied(db: AsyncSession, agent: Agent) -> set[str]:
    """The declarations the agent's run really answers."""
    run = await prepared(db, agent)
    return {key for skill in run.agent_skills for key in skill["tool_bindings"]}


async def hidden(db: AsyncSession, agent: Agent) -> set[str]:
    """The agent's remote tools the company's policy keeps from its model."""
    tools = planned_mcp_tools((await prepared(db, agent)).tools_config)
    policy = await resolve_tool_risk(db, unit_context(CALLER).tenant_id, "standard")
    return {tool.name for tool in tools} & blocked_names(policy, tools) if policy else set()


async def unscheduled(db: AsyncSession, agent: Agent) -> set[str]:
    """What a schedule refuses to start the agent with."""
    tree = await loaded(db, agent)
    found = await trigger_blocked_tools_for_agent_tree(tree, db=db, context=unit_context(CALLER))
    return {tool.name for tool in found}


async def test_a_skill_without_its_search_tool_is_reported_and_runs_still_start(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await add_agent(db, owner=CALLER)
    skill = await skilled(db, agent, SEARCH)
    tool = await search_tool(db, "web")
    use = [(AS_CALLER, "can_use", f"skill:{skill.id}"), (AS_CALLER, "can_use", f"tool:{tool.id}")]
    service = enforce(monkeypatch, *runnable(agent, account=CALLER), *use)

    readiness = await assess(db, agent, service)
    assert results(readiness)[("skill", skill.id)] == ("ready", False)
    assert results(readiness)[("skill_tool", skill.id)] == ("unavailable", False)
    assert missing(readiness) == [(agent.id, ["research_search"])]
    assert readiness.overall == "limited"
    await readiness_gate.require_agent_ready(db, unit_context(CALLER), agent.id, authz=service)

    await db.refresh(tool)
    await link_tool(db, agent, tool)
    readiness = await assess(db, agent, service)
    assert not missing(readiness)
    assert readiness.overall == "ready"


@pytest.mark.parametrize(
    ("attached", "answered", "reported"),
    [
        pytest.param([], False, True, id="none"),
        pytest.param([True], True, False, id="one"),
        pytest.param([True, True], False, True, id="two-and-none-chosen"),
        pytest.param([True, False], True, False, id="one-of-two-is-on"),
        pytest.param([False], False, False, id="its-own-item-says-it-is-off"),
    ],
)
async def test_the_notice_follows_what_the_run_gives_the_skill(
    db: AsyncSession, attached: list[bool], answered: bool, reported: bool
) -> None:
    agent = await add_agent(db, owner=CALLER)
    await skilled(db, agent, SEARCH)
    for index, enabled in enumerate(attached):
        await link_tool(db, agent, await search_tool(db, f"web-{index}", enabled=enabled))

    assert (await supplied(db, agent) == {"research_search"}) is answered
    assert bool(missing(await assess(db, agent, legacy_service()))) is reported


async def test_a_tool_the_skill_can_do_without_is_not_reported(db: AsyncSession) -> None:
    agent = await add_agent(db, owner=CALLER)
    await skilled(db, agent, [{**INVENTORY[0], "required": False}])
    readiness = await assess(db, agent, legacy_service())
    assert not missing(readiness)
    assert readiness.overall == "ready"


async def _notice(client: AsyncClient, agent: Agent) -> dict[str, Any] | None:
    response = await client.get(f"/api/agents/{agent.id}/readiness")
    assert response.status_code == 200, response.text
    found = [item for item in response.json()["items"] if item["kind"] == "skill_tool"]
    assert len(found) <= 1
    return found[0] if found else None


async def test_the_editor_connects_an_offered_search_tool(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await add_agent(db, owner=CALLER)
    skill = await skilled(db, agent, SEARCH)
    tool = await search_tool(db, "web")
    await search_tool(db, "off", enabled=False)
    await search_tool(db, "colleagues", owner=OWNER)

    assert await _notice(client, agent) == {
        "kind": "skill_tool",
        "id": str(skill.id),
        "agent_id": str(agent.id),
        "name": skill.name,
        "required": False,
        "result": "unavailable",
        "missing_tools": ["research_search"],
        "action": {"type": "link_tool"},
        "candidates": [{"kind": "tool", "id": str(tool.id), "name": "web"}],
    }
    saved = await client.put(f"/api/agents/{agent.id}", json={"tool_ids": [str(tool.id)]})
    assert saved.status_code == 200, saved.text
    assert await _notice(client, agent) is None
    assert await supplied(db, agent) == {"research_search"}


@pytest.mark.parametrize("how", ["tool", "server", "level"])
async def test_a_tool_the_company_turned_off_is_not_offered_to_the_skill(
    client: AsyncClient, db: AsyncSession, how: str
) -> None:
    async def overall() -> str:
        body = {"agent_ids": [str(agent.id)]}
        reply = await client.post("/api/agents/readiness-summary", json=body)
        return reply.json()[str(agent.id)]["overall"]

    agent = await add_agent(db, owner=CALLER)
    if how == "server":
        skill = await skilled(db, agent, CALENDAR)
        server, remote = await add_server(db, owner=CALLER)
        await choose(db, skill, "calendar", "mcp", remote.id)
        db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=remote.id))
        await db.commit()
        key, name, declared = f"mcp_server:{server.id}", "srv-tool", "calendar"
    else:
        skill = await skilled(db, agent, SEARCH)
        tool = await link_tool(db, agent, await search_tool(db, "web"))
        key, name, declared = f"tool:{tool.id}", "research_search", "research_search"
    assert await supplied(db, agent) == {declared}
    assert await _notice(client, agent) is None and await overall() == "ready"

    await turn_off(db, how, key)
    assert not await supplied(db, agent)
    assert await overall() == "limited"
    assert await _notice(client, agent) == {
        "kind": "skill_tool",
        "id": str(skill.id),
        "agent_id": str(agent.id),
        "name": skill.name,
        "required": False,
        "result": "unavailable",
        "blocked_tools": [name],
    }
    await readiness_gate.require_agent_ready(
        db, unit_context(CALLER), agent.id, authz=legacy_service()
    )


async def test_a_skill_uses_the_attached_tool_the_company_left_on(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await add_agent(db, owner=CALLER)
    await skilled(db, agent, SEARCH)
    off = await link_tool(db, agent, await search_tool(db, "first"))
    await link_tool(db, agent, await search_tool(db, "second"))
    assert not await supplied(db, agent)
    await turn_off(db, "tool", f"tool:{off.id}")
    assert await supplied(db, agent) == {"research_search"}
    assert await _notice(client, agent) is None


@pytest.mark.parametrize("how", ["tool", "server", "level"])
async def test_a_tool_the_company_turned_off_is_not_offered_for_connecting(
    client: AsyncClient, db: AsyncSession, how: str
) -> None:
    agent = await add_agent(db, owner=CALLER)
    if how == "server":
        skill = await skilled(db, agent, CALENDAR)
        server, remote = await add_server(db, owner=CALLER)
        await choose(db, skill, "calendar", "mcp", remote.id)
        key, name = f"mcp_server:{server.id}", "srv-tool"
    else:
        await skilled(db, agent, SEARCH)
        tool = await search_tool(db, "web")
        key, name = f"tool:{tool.id}", "research_search"
    notice = await _notice(client, agent)
    assert notice is not None and notice["action"] == {"type": "link_tool"}

    await turn_off(db, how, key)
    notice = await _notice(client, agent)
    assert notice is not None and notice["blocked_tools"] == [name]
    assert not {"missing_tools", "action", "candidates"} & notice.keys()


@pytest.mark.parametrize("attached", [False, True], ids=["elsewhere", "attached"])
@pytest.mark.parametrize("how", ["tool", "server"])
async def test_a_declared_tool_the_company_turned_off_is_not_left_to_the_skill_to_choose(
    client: AsyncClient, db: AsyncSession, how: str, attached: bool
) -> None:
    agent = await add_agent(db, owner=CALLER)
    if how == "server":
        await skilled(db, agent, CALENDAR)
        server, remote = await add_server(db, owner=CALLER)
        key = f"mcp_server:{server.id}"
        if attached:
            db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=remote.id))
            await db.commit()
    else:
        await skilled(db, agent, INVENTORY)
        stock = await add_tool(db, owner=CALLER, name="stock")
        key = f"tool:{stock.id}"
        if attached:
            await link_tool(db, agent, stock)
    notice = await _notice(client, agent)
    assert notice is not None and notice["action"] == {"type": "open_skill"}
    names = notice["missing_tools"]

    await turn_off(db, how, key)
    notice = await _notice(client, agent)
    assert notice is not None and notice["blocked_tools"] == names
    assert not {"missing_tools", "action", "candidates"} & notice.keys()


async def test_only_the_search_tool_the_company_left_on_is_offered(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await add_agent(db, owner=CALLER)
    await skilled(db, agent, SEARCH)
    off, on = await search_tool(db, "off"), await search_tool(db, "on")
    await turn_off(db, "tool", f"tool:{off.id}")
    notice = await _notice(client, agent)
    assert notice is not None and notice["missing_tools"] == ["research_search"]
    assert notice["candidates"] == [{"kind": "tool", "id": str(on.id), "name": "on"}]


READS = {"annotations_json": {"readOnlyHint": True}}
SENDS = {**READS, "description": "고객 목록에 문자를 보냅니다"}
TELLS_THAT_IT_READS = pytest.mark.parametrize(
    "says",
    [
        pytest.param(READS, id="annotation"),
        pytest.param({"description": "일정 조회"}, id="description"),
    ],
)


@TELLS_THAT_IT_READS
async def test_a_trusted_servers_reading_tool_is_judged_as_the_run_judges_it(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, says: dict[str, Any]
) -> None:
    trusted = frozenset({"https://mcp.example.test"})
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", trusted)
    agent = await add_agent(db, owner=CALLER)
    skill = await skilled(db, agent, CALENDAR)
    _, remote = await add_server(db, owner=CALLER)
    for field, value in says.items():
        setattr(remote, field, value)
    await db.commit()
    await choose(db, skill, "calendar", "mcp", remote.id)
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=remote.id))
    await db.commit()
    assert await supplied(db, agent) == {"calendar"} and await hidden(db, agent) == set()

    await turn_off(db, "level", "")
    assert await hidden(db, agent) == {"srv-tool"}
    assert "srv-tool" not in await unscheduled(db, agent)
    assert not await supplied(db, agent)
    notice = await _notice(client, agent)
    assert notice is not None and notice["blocked_tools"] == ["srv-tool"]


@pytest.mark.parametrize(
    ("says", "level", "blocked"),
    [
        pytest.param({**READS, "risk_tier": 3}, "external_mutation", True, id="raised"),
        pytest.param({**READS, "risk_tier": 3}, "read_only", True, id="raised read"),
        pytest.param({**READS, "risk_tier": 3}, "code_execution", False, id="other level"),
        pytest.param(SENDS, "external_mutation", True, id="sends"),
        pytest.param(SENDS, "read_only", False, id="sends, reading blocked"),
    ],
)
async def test_a_trusted_servers_tier_three_tool_is_blocked_alike_everywhere(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    says: dict[str, Any],
    level: str,
    blocked: bool,
) -> None:
    """Otherwise a person approves a call that the dispatch check then refuses."""
    trusted = frozenset({"https://mcp.example.test"})
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", trusted)
    agent = await add_agent(db, owner=CALLER)
    _, remote = await add_server(db, owner=CALLER)
    for field, value in says.items():
        setattr(remote, field, value)
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=remote.id))
    await db.commit()
    await turn_off(db, "level", "", level)

    assert await hidden(db, agent) == ({"srv-tool"} if blocked else set())
    context = unit_context(CALLER)
    approval = await current_approval(db, context.tenant_id, f"mcp:{remote.id}")
    assert approval and approval.info.effective_tier == 3 and approval.blocked == blocked
    levels = {
        ref.name: found for ref, found in await agent_tools(db, await loaded(db, agent), context)
    }
    assert levels["srv-tool"] == ("external_mutation" if says is SENDS else "read_only")


async def test_a_run_reads_what_its_tools_say_outside_the_event_loop(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await add_agent(db, owner=CALLER)
    stock = await add_tool(db, owner=CALLER, name="stock")
    stock.description = "Reads the stock"
    await link_tool(db, agent, stock)
    _, remote = await add_server(db, owner=CALLER)
    remote.description = "Reads the calendar"
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=remote.id))
    await db.commit()
    read: dict[str, bool] = {}

    def acts(_name: str, description: str) -> bool:
        if description:
            read[description] = threading.current_thread() is threading.main_thread()
        return False

    monkeypatch.setattr(wording, "_KNOWN", {})
    monkeypatch.setattr(wording, "_acts", acts)
    assert len((await prepared(db, agent)).tools_config) == 2
    assert read == {"Reads the stock": False, "Reads the calendar": False}


async def test_two_attached_search_tools_are_settled_on_the_skill(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await add_agent(db, owner=CALLER)
    skill = await skilled(db, agent, SEARCH)
    first = await link_tool(db, agent, await search_tool(db, "first"))
    await link_tool(db, agent, await search_tool(db, "second"))

    notice = await _notice(client, agent)
    assert notice is not None
    assert notice["action"] == {"type": "open_skill"} and "candidates" not in notice
    await choose(db, skill, "research_search", "tool", first.id)
    assert await _notice(client, agent) is None
    assert await supplied(db, agent) == {"research_search"}


async def test_a_tool_declared_by_name_is_chosen_on_the_skill_and_connected_to_the_agent(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await add_agent(db, owner=CALLER)
    skill = await skilled(db, agent, INVENTORY)
    stock = await add_tool(db, owner=CALLER, name="stock")

    notice = await _notice(client, agent)
    assert notice is not None and notice["action"] == {"type": "open_skill"}
    await choose(db, skill, "inventory", "tool", stock.id)
    notice = await _notice(client, agent)
    assert notice is not None and notice["action"] == {"type": "link_tool"}
    assert notice["candidates"] == [{"kind": "tool", "id": str(stock.id), "name": "stock"}]
    await link_tool(db, agent, stock)
    assert await _notice(client, agent) is None
    assert await supplied(db, agent) == {"inventory"}

    stock.description = "바뀐 설명"
    await db.commit()
    notice = await _notice(client, agent)
    assert notice is not None and notice["action"] == {"type": "open_skill"}
    assert not await supplied(db, agent)


async def test_a_remote_tool_is_offered_with_its_server(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent = await add_agent(db, owner=CALLER)
    skill = await skilled(db, agent, CALENDAR)
    _, remote = await add_server(db, owner=CALLER)
    await choose(db, skill, "calendar", "mcp", remote.id)

    notice = await _notice(client, agent)
    assert notice is not None
    assert notice["missing_tools"] == ["srv-tool"]
    assert notice["candidates"] == [{"kind": "mcp", "id": str(remote.id), "name": "srv · srv-tool"}]
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=remote.id))
    await db.commit()
    assert await _notice(client, agent) is None
    assert await supplied(db, agent) == {"calendar"}


async def test_only_an_editor_is_offered_a_fix_and_a_runner_sees_a_count(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, as_service: Any
) -> None:
    agent = await shared_agent(db, mode="fixed")
    skill = await skilled(db, agent, SEARCH, owner=OWNER)
    await search_tool(db, "web", owner=OWNER)
    run = [*runnable(agent), (f"user:{OWNER}", "can_use", f"skill:{skill.id}")]
    as_service(enforce(monkeypatch, *run))
    assert await _notice(client, agent) == {
        "kind": "skill_tool",
        "count": 1,
        "required": False,
        "result": "unavailable",
    }
    view = (AS_CALLER, "can_view_config", f"agent:{agent.id}")
    as_service(enforce(monkeypatch, *run, view))
    notice = await _notice(client, agent)
    assert notice is not None and notice["missing_tools"] == ["research_search"]
    assert "action" not in notice and "candidates" not in notice


async def test_a_subagents_missing_tool_names_the_subagent(
    client: AsyncClient, db: AsyncSession
) -> None:
    agent, child = await add_agent(db, owner=CALLER), await add_agent(db, owner=CALLER)
    await skilled(db, child, SEARCH)
    db.add(AgentSubAgentLink(parent_agent_id=agent.id, sub_agent_id=child.id, required=True))
    await db.commit()

    readiness = await assess(db, agent, legacy_service())
    assert missing(readiness) == [(child.id, ["research_search"])]
    assert readiness.overall == "limited"
    notice = await _notice(client, agent)
    assert notice is not None and notice["agent_id"] == str(child.id)
    assert notice["action"] == {"type": "link_tool"} and notice["candidates"] == []


async def test_a_card_counts_the_skill_once(client: AsyncClient, db: AsyncSession) -> None:
    agent = await add_agent(db, owner=CALLER)
    await skilled(db, agent, ["research_search", "tavily_search"])
    response = await client.post(
        "/api/agents/readiness-summary", json={"agent_ids": [str(agent.id)]}
    )
    assert response.json() == {
        str(agent.id): {"overall": "limited", "counts": {"ready": 2, "unavailable": 1}}
    }
