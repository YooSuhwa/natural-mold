"""Tool connection card, step 3-4: what a run that leaves an optional MCP server out offers
in its place, and what its notice still lists.

Promises (acceptance 3-A7, 3-A15, spec 3-4):

* with the runtime and card flags, a left-out MCP server's skipped item carries, inside
  only, the inputs of a connection substitute for each of its tools with an approved
  input schema (server name, original tool name, the approved definition and its key);
  ``to_public`` never shows them and the run's metadata keeps them without the
  definitions;
* an MCP tool without an approved definition, an MCP Apps tool only the app sees and a link
  only the owner can fix get no substitute;
* a left-out tool of Moldy's own is offered with its config, under the same limits;
* nor does a tool the company's tool policy switches off (the tool or its server) or
  blocks by the risk level it has when connected: the connected run hides it too, so the
  notice keeps listing it. A tool the company lets run keeps its offer and its level;
* nor one whose substitute the policy would hide, judged as Deep Agents' own tool of its
  name (it has no ref or level of its own): the model could never call it;
* nor one named like another tool of the run, the agent's own or one Deep Agents adds: its
  substitute would take that tool's place, so the notice keeps listing the tool;
* only a chat run offers one: an Agent API call, a schedule, a workflow step and a
  subagent have nobody to answer the card, so they keep the 1-1 notice (p5: a left-out
  optional tool runs without a 409);
* with the runtime flag off the item is the 1-1 item, unchanged;
* the snapshot notice leaves out an item whose tools all got a substitute in a run whose
  guard was pinned; a run without the pin, or an item stored before 3-4 (no offer), keeps
  today's notice;
* a subagent's items never carry an offer into the parent run (its graph refuses), and
  a subagent that left out the parent's own server keeps the parent's offer.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import (
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.runtime.connection_guard import GUARD_PIN_KEY
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.chat_gateway_origin import gateway_origin
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.mcp import review
from app.models.conversation_run import ConversationRun
from app.models.mcp_tool import McpTool
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.tool import AgentToolLink
from app.schemas.ag_ui_snapshot import AgUiSnapshotMessageLink
from app.services import ag_ui_snapshot, chat_service
from app.tools.keys import builtin_key
from tests.authz.d04_support import add_tool
from tests.authz.e01_support import seed
from tests.authz.f05_support import (
    CALLER,
    OWNER,
    enforce,
    identity,
    loaded,
    per_user_server,
    per_user_tool,
    shared_agent,
)
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context

ME = f"user:{CALLER}"
SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string", "description": "What to look for"}},
    "required": ["query"],
}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


@pytest.fixture
def flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", True)


async def _approve(db: AsyncSession, server: Any, *, schema: dict[str, Any] | None) -> McpTool:
    """The server's tool as an approved review left it (description, schema, fingerprint)."""
    row = await db.scalar(select(McpTool).where(McpTool.server_id == server.id))
    assert row is not None
    row.description = "Search the wiki"
    row.input_schema = schema
    row.review_state = "approved"
    row.approved_fingerprint = "f" * 64 if schema is not None else None
    await db.commit()
    return row


async def _build(
    db: AsyncSession, agent: Any, authz: Any, run_identity: Any = None
) -> list[dict[str, Any]]:
    skipped: list[dict[str, Any]] = []
    run_identity = run_identity or identity(agent, CALLER)
    await chat_service.build_tools_config(
        await loaded(db, agent),
        context=unit_context(run_identity.caller_user_id),
        db=db,
        identity=run_identity,
        authz=authz,
        skipped=skipped,
    )
    return skipped


def _run_as_owner(agent: Any, source: AgentRunSource) -> Any:
    """A fixed-identity run the owner starts from ``source``: the owner fixes the link."""
    return resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name or make_agent_runtime_name(agent.id),
        identity_mode=agent.identity_mode,
        source=source,
        caller_user_id=OWNER,
    )


async def _left_out_server(db: AsyncSession, schema: dict[str, Any] | None) -> tuple[Any, Any]:
    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    tool = await _approve(db, server, schema=schema)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    return (agent, authz), (server, tool)


async def test_a_left_out_server_offers_a_substitute_inside_only(
    db: AsyncSession, flags: None
) -> None:
    (agent, authz), (server, tool) = await _left_out_server(db, SCHEMA)

    [item] = await _build(db, agent, authz)

    assert (item["reason"], item["required"], item["connect"]["kind"]) == (
        "missing",
        False,
        "binding",
    )
    offer = item[requirements.SUBSTITUTE_KEY]
    assert offer["mcp_server_name"] == server.name
    [entry] = offer["tools"]
    assert entry["mcp_tool_id"] == str(tool.id)
    assert entry["mcp_tool_name"] == tool.name
    assert entry["mcp_reviewed_fingerprint"] == "f" * 64
    assert entry["mcp_approved_definition"] == review.approved_definition(tool)
    assert entry["mcp_approved_definition"]["input_schema"] == SCHEMA
    assert requirements.substituted(item)

    public = requirements.to_public(item, viewer_user_id=CALLER, can_view_config=True)
    assert requirements.SUBSTITUTE_KEY not in public
    assert "mcp_approved_definition" not in repr(public)

    run = ConversationRun(metadata_json={})
    requirements.record_skipped(run, [item])
    [stored] = (run.metadata_json or {})[requirements.SKIPPED_KEY]
    [kept] = stored[requirements.SUBSTITUTE_KEY]["tools"]
    assert kept == {
        "mcp_tool_id": str(tool.id),
        "mcp_tool_name": tool.name,
        "mcp_reviewed_fingerprint": "f" * 64,
    }
    assert requirements.substituted(stored)


async def test_a_tool_without_an_approved_definition_gets_no_substitute(
    db: AsyncSession, flags: None
) -> None:
    (agent, authz), _ = await _left_out_server(db, None)
    [item] = await _build(db, agent, authz)
    assert requirements.SUBSTITUTE_KEY not in item
    assert not requirements.substituted(item)


@pytest.mark.parametrize(("visibility", "offered"), [(["app"], False), (["model", "app"], True)])
async def test_an_mcp_apps_tool_only_the_app_sees_gets_no_substitute(
    db: AsyncSession, flags: None, visibility: list[str], offered: bool
) -> None:
    """The connected run hides a tool its reviewed metadata shows only to the app, so the
    left-out run offers the model no substitute for it either."""
    (agent, authz), (_, tool) = await _left_out_server(db, SCHEMA)
    tool.metadata_json = {"ui": {"resourceUri": "ui://wiki/search", "visibility": visibility}}
    await db.commit()

    [item] = await _build(db, agent, authz)

    assert (requirements.SUBSTITUTE_KEY in item) is offered
    assert requirements.substituted(item) is offered


@pytest.mark.parametrize(
    "source",
    [
        AgentRunSource.CHANNEL,
        AgentRunSource.TRIGGER,
        AgentRunSource.WORKFLOW,
        AgentRunSource.SUBAGENT,
    ],
)
async def test_a_run_nobody_answers_offers_no_substitute(
    db: AsyncSession, flags: None, source: AgentRunSource
) -> None:
    agent = await shared_agent(db, mode="fixed")
    server = await per_user_server(db, agent)
    await _approve(db, server, schema=SCHEMA)
    owner = f"user:{OWNER}"
    authz = enforce(
        (owner, "can_run", f"agent:{agent.id}"), (owner, "can_use", f"mcp_server:{server.id}")
    )

    [chat] = await _build(db, agent, authz, _run_as_owner(agent, AgentRunSource.CHAT))
    [other] = await _build(db, agent, authz, _run_as_owner(agent, source))

    assert requirements.SUBSTITUTE_KEY in chat
    assert requirements.SUBSTITUTE_KEY not in other
    assert not requirements.substituted(other)
    assert requirements.without_substitute([chat]) == [other]


async def test_an_optional_built_in_tool_is_offered_with_its_own_config(
    db: AsyncSession, flags: None
) -> None:
    agent = await shared_agent(db)
    optional = await per_user_tool(db, agent)
    authz = enforce((ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"tool:{optional.id}"))
    [item] = await _build(db, agent, authz)
    assert item["resource"]["type"] == "tool"
    config = item[requirements.SUBSTITUTE_KEY]["tool"]
    assert (config["tool_id"], config["name"]) == (str(optional.id), optional.name)
    assert (config["credentials"], config["credential_id"]) == (None, None)
    assert requirements.substituted(item)
    public = requirements.to_public(item, viewer_user_id=CALLER, can_view_config=True)
    assert requirements.SUBSTITUTE_KEY not in public

    run = ConversationRun(metadata_json={})
    requirements.record_skipped(run, [item])
    [stored] = (run.metadata_json or {})[requirements.SKIPPED_KEY]
    assert stored[requirements.SUBSTITUTE_KEY] == {"tool": {"tool_id": str(optional.id)}}


@pytest.mark.parametrize("case", ["chat", "blocked", "name_taken", "scheduled"])
async def test_a_built_in_tool_the_run_could_not_call_is_not_offered(
    db: AsyncSession, flags: None, case: str
) -> None:
    agent = await shared_agent(db, mode="fixed")
    optional = await per_user_tool(db, agent)
    allowed = [optional]
    if case == "blocked":
        key = f"tool:{optional.id}"
        db.add(ResourcePolicy(tenant_id=TEST_TENANT_ID, resource_key=key, enabled=False))
    if case == "name_taken":
        allowed.append(await add_tool(db, owner=OWNER, name=optional.name))
        db.add(AgentToolLink(agent_id=agent.id, tool_id=allowed[-1].id))
    await db.commit()
    owner = f"user:{OWNER}"
    authz = enforce(
        (owner, "can_run", f"agent:{agent.id}"),
        *((owner, "can_use", f"tool:{tool.id}") for tool in allowed),
    )
    source = AgentRunSource.TRIGGER if case == "scheduled" else AgentRunSource.CHAT

    [item] = await _build(db, agent, authz, _run_as_owner(agent, source))

    assert (requirements.SUBSTITUTE_KEY in item) is (case == "chat")
    assert requirements.substituted(item) is (case == "chat")


async def test_with_the_runtime_flag_off_the_item_is_unchanged(
    db: AsyncSession, flags: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    (agent, authz), _ = await _left_out_server(db, SCHEMA)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", False)
    [item] = await _build(db, agent, authz)
    assert requirements.SUBSTITUTE_KEY not in item


async def _company(db: AsyncSession, case: str, server: Any, tool: McpTool) -> None:
    """The company's tool policy for ``case``, saved where the run reads it."""
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    keys = {
        "server_off": (f"mcp_server:{server.id}", False),
        "tool_off": (f"mcp:{tool.id}", False),
        "other_tool_off": (f"mcp:{uuid4()}", False),
        "tool_on_in_blocked_level": (f"mcp:{tool.id}", True),
        "built_in_of_its_name_off": (builtin_key(tool.name), False),
    }
    levels = {
        "level_block": "external_mutation",
        "tool_on_in_blocked_level": "external_mutation",
        "read_only_block": "read_only",
        "code_execution_block": "code_execution",
    }
    if case in keys:
        key, enabled = keys[case]
        db.add(ResourcePolicy(tenant_id=TEST_TENANT_ID, resource_key=key, enabled=enabled))
    if case in levels:
        tenant.settings = {
            **(tenant.settings or {}),
            "guardrails": {"mode": "open", "tool_risk": {levels[case]: "block"}},
        }
    await db.commit()


@pytest.mark.parametrize("case", ["server_off", "tool_off", "level_block"])
async def test_a_tool_the_company_switches_off_or_blocks_gets_no_substitute(
    db: AsyncSession, flags: None, case: str
) -> None:
    """The connected run hides a tool the company switched off, or whose risk level it
    blocks (an MCP tool that is not read-only changes things elsewhere), so the left-out run
    offers the model no substitute for it and the notice keeps listing it."""
    (agent, authz), (server, tool) = await _left_out_server(db, SCHEMA)
    await _company(db, case, server, tool)

    [item] = await _build(db, agent, authz)

    assert item["tool_names"] == [tool.name]
    assert requirements.SUBSTITUTE_KEY not in item
    assert not requirements.substituted(item)


@pytest.mark.parametrize("case", ["other_tool_off", "tool_on_in_blocked_level"])
async def test_a_tool_the_company_lets_run_keeps_its_substitute(
    db: AsyncSession, flags: None, case: str
) -> None:
    """Another tool's switch, or this tool switched on inside a blocked level, leaves the
    offer; it keeps the connected tool's level for the run's own policy, never stored."""
    (agent, authz), (server, tool) = await _left_out_server(db, SCHEMA)
    await _company(db, case, server, tool)

    [item] = await _build(db, agent, authz)

    [entry] = item[requirements.SUBSTITUTE_KEY]["tools"]
    assert (entry["mcp_tool_id"], entry["mcp_risk_level"]) == (str(tool.id), "external_mutation")
    assert requirements.substituted(item)
    run = ConversationRun(metadata_json={})
    requirements.record_skipped(run, [item])
    [stored] = (run.metadata_json or {})[requirements.SKIPPED_KEY]
    [kept] = stored[requirements.SUBSTITUTE_KEY]["tools"]
    assert "mcp_risk_level" not in kept


async def test_a_read_only_tool_keeps_its_substitute_when_changes_are_blocked(
    db: AsyncSession, flags: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A trusted server's tool its approved annotations mark read-only is read-only when
    connected, so blocking tools that change things elsewhere leaves its substitute."""
    (agent, authz), (server, tool) = await _left_out_server(db, SCHEMA)
    origin = gateway_origin(server.url)
    assert origin is not None
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", frozenset({origin}))
    tool.description = "Wiki pages"
    tool.annotations_json = {"readOnlyHint": True}
    await _company(db, "level_block", server, tool)

    [item] = await _build(db, agent, authz)

    [entry] = item[requirements.SUBSTITUTE_KEY]["tools"]
    assert entry["mcp_risk_level"] == "read_only"


@pytest.mark.parametrize(
    ("case", "name"),
    [
        ("built_in_of_its_name_off", "search"),
        ("read_only_block", "search"),
        ("read_only_block", "write_file"),
        ("code_execution_block", "execute"),
    ],
)
async def test_a_substitute_the_company_would_hide_is_not_offered(
    db: AsyncSession, flags: None, case: str, name: str
) -> None:
    """A substitute has no ref or risk level of its own, so the run's policy judges it as
    Deep Agents' own tool of its name, at that tool's level (read-only for other names), and
    as a read-only tool when another server's tool of that name gets it renamed. One that
    judgment hides is not offered: the model could never call it, so the notice keeps
    listing the tool."""
    (agent, authz), (server, tool) = await _left_out_server(db, SCHEMA)
    tool.name = name
    await _company(db, case, server, tool)

    [item] = await _build(db, agent, authz)

    assert item["tool_names"] == [name]
    assert requirements.SUBSTITUTE_KEY not in item
    assert not requirements.substituted(item)


@pytest.mark.parametrize("name", ["read_file", "write_file", "ls", "task", "write_todos"])
async def test_a_tool_named_like_a_deep_agents_tool_gets_no_substitute(
    db: AsyncSession, flags: None, name: str
) -> None:
    """Deep Agents gives its own tools these names: a substitute of one would take that
    tool's place (reading a skill's SKILL.md would ask for the connection), or a stored
    runtime policy would drop it after the notice left the tool out."""
    (agent, authz), (_, tool) = await _left_out_server(db, SCHEMA)
    tool.name = name
    await db.commit()

    [item] = await _build(db, agent, authz)

    assert item["tool_names"] == [name]
    assert requirements.SUBSTITUTE_KEY not in item
    assert not requirements.substituted(item)


@pytest.mark.parametrize(("own_name", "offered"), [("search_pages", False), ("other", True)])
async def test_a_tool_named_like_one_of_the_agents_own_tools_gets_no_substitute(
    db: AsyncSession, flags: None, own_name: str, offered: bool
) -> None:
    """The agent's own tool keeps its name: a substitute of that name would take its place
    in the graph, or go with it when the company blocks that tool."""
    (agent, _), (server, tool) = await _left_out_server(db, SCHEMA)
    tool.name = "search_pages"
    own = await add_tool(db, owner=OWNER, name=own_name)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=own.id))
    await db.commit()
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"),
        (ME, "can_use", f"mcp_server:{server.id}"),
        (ME, "can_use", f"tool:{own.id}"),
    )

    [item] = await _build(db, agent, authz)

    assert item["tool_names"] == ["search_pages"]
    assert (requirements.SUBSTITUTE_KEY in item) is offered
    assert requirements.substituted(item) is offered


async def test_a_tool_named_like_an_own_tool_with_a_korean_name_gets_no_substitute(
    db: AsyncSession, flags: None
) -> None:
    """An own tool whose name keeps no usable character runs under its definition key
    (http_request), so a left-out tool of that name gets no substitute either."""
    (agent, _), (server, tool) = await _left_out_server(db, SCHEMA)
    tool.name = "http_request"
    own = await add_tool(db, owner=OWNER, name="요청 보내기")
    db.add(AgentToolLink(agent_id=agent.id, tool_id=own.id))
    await db.commit()
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"),
        (ME, "can_use", f"mcp_server:{server.id}"),
        (ME, "can_use", f"tool:{own.id}"),
    )

    [item] = await _build(db, agent, authz)

    assert item["tool_names"] == ["http_request"]
    assert requirements.SUBSTITUTE_KEY not in item
    assert not requirements.substituted(item)


def _item(**overrides: Any) -> dict[str, Any]:
    base = requirements.requirement(
        reason="missing",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Wiki",
        subject_user_id=CALLER,
        requester_user_id=CALLER,
        connect_kind="binding",
        required=False,
        tool_names=["search"],
    )
    return {**base, **overrides}


def _offered(item: dict[str, Any]) -> dict[str, Any]:
    return requirements.offer_substitutes(
        item, "wiki", [{"mcp_tool_id": "t", "mcp_tool_name": "search"}]
    )


def test_a_connection_the_runner_cannot_fix_is_offered_and_stays_in_the_notice() -> None:
    owners = requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Wiki",
        subject_user_id=OWNER,
        requester_user_id=CALLER,
        connect_kind="oauth",
        required=False,
        tool_names=["search"],
    )
    transient = _item(reason="transient", connect={**_item()["connect"], "kind": "none"})
    offers = [_offered(item) for item in (_item(), owners, transient)]
    assert all(requirements.SUBSTITUTE_KEY in offer for offer in offers)
    assert [requirements.substituted(offer) for offer in offers] == [True, False, False]
    assert requirements.SUBSTITUTE_KEY not in _offered(
        _item(resource={"type": "tool", "id": "x", "name": "t"})
    )


def test_a_partly_substituted_item_stays_in_the_notice() -> None:
    item = requirements.offer_substitutes(
        _item(tool_names=["search", "write"]),
        "wiki",
        [{"mcp_tool_id": "t", "mcp_tool_name": "search"}],
    )
    assert not requirements.substituted(item)


def _snapshot(metadata: dict[str, Any]) -> list[dict[str, Any]] | None:
    run_id = uuid4()
    run = ConversationRun(id=run_id, metadata_json=metadata)
    links = [AgUiSnapshotMessageLink(message_id="a", physical_run_id=str(run_id))]
    ag_ui_snapshot._attach_connection_skipped(
        [{"id": "a", "role": "assistant", "content": "answer"}],
        links,
        ag_ui_snapshot._skipped_by_run({run_id: run}),
        unit_context(CALLER),
        can_view_config=True,
    )
    return links[0].connection_skipped


def test_the_notice_leaves_out_what_a_pinned_run_substituted() -> None:
    substituted = _offered(_item())
    plain = _item(resource={"type": "mcp_server", "id": str(uuid4()), "name": "Drive"})
    run = ConversationRun(metadata_json={})
    requirements.record_skipped(run, [substituted, plain])
    stored = dict(run.metadata_json or {})

    shown = _snapshot({**stored, GUARD_PIN_KEY: True})
    assert [entry["resource"]["name"] for entry in shown or []] == ["Drive"]
    assert all(requirements.SUBSTITUTE_KEY not in entry for entry in shown or [])

    only = _snapshot(
        {requirements.SKIPPED_KEY: stored[requirements.SKIPPED_KEY][:1], GUARD_PIN_KEY: True}
    )
    assert only is None


@pytest.mark.parametrize("pin", [None, False])
def test_a_run_without_the_guard_pin_keeps_the_whole_notice(pin: bool | None) -> None:
    run = ConversationRun(metadata_json={})
    requirements.record_skipped(run, [_offered(_item())])
    metadata = dict(run.metadata_json or {})
    if pin is not None:
        metadata[GUARD_PIN_KEY] = pin
    shown = _snapshot(metadata)
    assert [entry["resource"]["name"] for entry in shown or []] == ["Wiki"]
    assert requirements.SUBSTITUTE_KEY not in (shown or [{}])[0]


def test_an_item_stored_before_substitutes_keeps_todays_notice() -> None:
    """A run recorded by 1-1 alone: no offer key, so nothing is substituted or hidden."""
    old = _item()
    shown = _snapshot({requirements.SKIPPED_KEY: [old], GUARD_PIN_KEY: True})
    assert shown == [requirements.to_public(old, viewer_user_id=CALLER, can_view_config=True)]
    assert requirements.substitute_tools(old) == []


def _parent(skipped: list[dict[str, Any]]) -> AgentConfig:
    plan = RuntimeAccessPlan(
        agent=None,  # type: ignore[arg-type]
        subject=None,  # type: ignore[arg-type]
        tool_links=(),
        mcp_tool_links=(),
        skill_links=(),
        sub_agent_links=(),
        connection_skipped=tuple(skipped),
    )
    return AgentConfig(
        provider="openai",
        model_name="fixture",
        api_key=None,
        base_url=None,
        system_prompt="x",
        tools_config=[],
        thread_id=str(uuid4()),
        org_context=unit_context(CALLER),
        access_plan=plan,
    )


def test_a_subagents_items_carry_no_offer_into_the_parent() -> None:
    cfg = _parent([])
    child = _offered(_item())
    cfg.add_connection_skipped([child])
    [merged] = cfg.connection_skipped
    assert requirements.SUBSTITUTE_KEY not in merged
    assert merged["resource"] == child["resource"]


def test_a_subagent_that_left_out_the_parents_server_keeps_the_parents_offer() -> None:
    """A caller-identity subagent left out the server the parent left out too (same link,
    same run account): the parent's graph still offers its substitute, and the notice
    still lists the tool the subagent left out without one."""
    caller = {requirements.LEFT_OUT_BY_KEY: str(CALLER)}
    own = _offered(_item(**caller))
    child = requirements.offer_substitutes(
        _item(resource=own["resource"], tool_names=["write"], **caller),
        "wiki",
        [{"mcp_tool_id": "c", "mcp_tool_name": "write"}],
    )
    cfg = _parent([own])

    cfg.add_connection_skipped([child])

    [merged] = cfg.connection_skipped
    assert requirements.substitute_tools(merged) == requirements.substitute_tools(own)
    assert [t["mcp_tool_name"] for t in requirements.substitute_tools(merged)] == ["search"]
    assert merged["tool_names"] == ["write"]
    assert not requirements.substituted(merged)


def test_a_subagent_that_left_out_the_same_tool_keeps_it_in_the_notice() -> None:
    """The subagent left out the very tool the parent offers a substitute for: the parent's
    graph keeps the substitute, but the subagent answered without the tool, so the pinned
    run's notice still lists the server (3-4: a refusing graph keeps the 1-1 notice)."""
    caller = {requirements.LEFT_OUT_BY_KEY: str(CALLER)}
    own = _offered(_item(**caller))
    child = _item(resource=own["resource"], **caller)
    cfg = _parent([own])

    cfg.add_connection_skipped([child])

    [merged] = cfg.connection_skipped
    assert [t["mcp_tool_name"] for t in requirements.substitute_tools(merged)] == ["search"]
    assert not requirements.substituted(merged)
    run = ConversationRun(metadata_json={})
    requirements.record_skipped(run, list(cfg.connection_skipped))
    shown = _snapshot({**dict(run.metadata_json or {}), GUARD_PIN_KEY: True})
    assert [entry["resource"]["name"] for entry in shown or []] == ["Wiki"]
    assert requirements.SUBSTITUTE_KEY not in (shown or [{}])[0]


def test_a_parent_offer_no_subagent_shares_still_leaves_the_notice() -> None:
    """A subagent that left out another server changes nothing about the parent's own
    substituted item: its notice is still left out."""
    caller = {requirements.LEFT_OUT_BY_KEY: str(CALLER)}
    own = _offered(_item(**caller))
    other = _item(resource={"type": "mcp_server", "id": str(uuid4()), "name": "Drive"}, **caller)
    cfg = _parent([own])

    cfg.add_connection_skipped([other])

    by_name = {item["resource"]["name"]: item for item in cfg.connection_skipped}
    assert requirements.substituted(by_name["Wiki"])
    assert not requirements.substituted(by_name["Drive"])
