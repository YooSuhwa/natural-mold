"""G-01: a linked MCP tool its server no longer lists is a readiness item (review stage 2).

Runs give such a tool a stub (``mcp_tool_loader._create_mcp_missing_stub``). Readiness reads
it from the last successful MCP health poll, which stamps ``last_seen_at`` on every tool the
server lists: a required one blocks (enforce: ``require_agent_ready`` refuses the run), an
optional one limits, and the server's item names the tools so the agent's owner can refresh
the server's tool list or remove them. The poll is the real writer here; only the remote
server's answer is faked.
"""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import legacy_service
from app.exceptions import AppError
from app.mcp import discovery
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.services import health_check, readiness_cache, readiness_gate, readiness_service
from app.services.mcp_health_poll import poll_mcp_servers_health
from app.services.readiness_service import Readiness
from tests.authz.d04_support import add_server
from tests.authz.e01_support import THIRD_USER_ID, add_agent, add_member, seed
from tests.authz.f05_support import CALLER
from tests.authz.g01_support import assess, enforce, runnable
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession


class Remote:
    """What the MCP server answers a probe (``connect_and_list``)."""

    def __init__(self) -> None:
        self.tools: list[str] = []
        self.error: str | None = None
        self.status: str | None = None

    async def connect_and_list(self, **_: Any) -> dict[str, Any]:
        if self.error is not None:
            failed = {"success": False, "server_info": {}, "tools": [], "error": self.error}
            return failed | ({"status": self.status} if self.status else {})
        tools = [{"name": name, "input_schema": {}} for name in self.tools]
        return {"success": True, "server_info": {}, "tools": tools, "error": None}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> AsyncIterator[None]:
    await seed(db)
    await add_member(db, THIRD_USER_ID)
    readiness_cache.invalidate_all()
    yield
    readiness_cache.invalidate_all()


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> Remote:
    fake = Remote()
    monkeypatch.setattr(discovery, "connect_and_list", fake.connect_and_list)
    return fake


async def poll() -> None:
    """One MCP health poll sweep (``mcp_health_poll``) over every server."""
    counters = await poll_mcp_servers_health(session_factory=TestSession)
    assert counters["checked"] > 0


async def linked(db: AsyncSession, **links: bool) -> tuple[Agent, McpServer]:
    """The caller's agent linking the named tools of one server (value: ``required``)."""
    agent = await add_agent(db, owner=CALLER)
    server, _ = await add_server(db, owner=CALLER)
    for name, required in links.items():
        await link(db, agent, server, name, required=required)
    return agent, server


async def link(
    db: AsyncSession,
    agent: Agent,
    server: McpServer,
    name: str,
    tool_id: UUID | None = None,
    **kw: Any,
) -> None:
    tool = McpTool(id=tool_id or uuid4(), server_id=server.id, name=name, input_schema={})
    db.add(tool)
    await db.flush()
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=tool.id, **kw))
    await db.commit()


def servers(readiness: Readiness) -> list[tuple[str, bool, list[str]]]:
    """The MCP server items as (result, required, missing tools)."""
    return sorted(
        (i.result, i.required, sorted(i.missing_tools))
        for i in readiness.items
        if i.kind == "mcp_server"
    )


async def switch_off(db: AsyncSession, server: McpServer, name: str) -> None:
    """An administrator switched the tool off (``review.is_usable``); the server lists it."""
    await db.execute(
        update(McpTool)
        .where(McpTool.server_id == server.id, McpTool.name == name)
        .values(enabled=False)
    )
    await db.commit()


async def test_a_required_tool_the_server_stopped_listing_blocks(
    db: AsyncSession, remote: Remote
) -> None:
    agent, _ = await linked(db, search=True, fetch=True)
    remote.tools = ["search"]
    await poll()
    readiness = await assess(db, agent, legacy_service())

    assert servers(readiness) == [("ready", True, []), ("unavailable", True, ["fetch"])]
    assert readiness.overall == "blocked"


async def test_an_optional_one_limits_and_listed_tools_add_no_item(
    db: AsyncSession, remote: Remote
) -> None:
    agent, _ = await linked(db, search=True, fetch=False)
    remote.tools = ["search", "fetch"]
    await poll()
    readiness = await assess(db, agent, legacy_service())
    assert servers(readiness) == [("ready", True, [])]
    assert readiness.overall == "ready"

    remote.tools = ["search"]
    await poll()
    readiness = await assess(db, agent, legacy_service())
    assert servers(readiness) == [("ready", True, []), ("unavailable", False, ["fetch"])]
    assert readiness.overall == "limited"

    remote.tools = ["search", "fetch"]
    await poll()
    assert servers(await assess(db, agent, legacy_service())) == [("ready", True, [])]


async def test_missing_tools_of_one_server_share_its_item(db: AsyncSession, remote: Remote) -> None:
    agent, server = await linked(db)
    await link(db, agent, server, "fetch", tool_id=UUID(int=1), required=False)
    await link(db, agent, server, "crawl", tool_id=UUID(int=2), required=True)
    await poll()
    readiness = await assess(db, agent, legacy_service())

    assert servers(readiness) == [("unavailable", True, ["crawl", "fetch"])]
    assert readiness_service.present(readiness)["items"][-1] == {
        "kind": "mcp_server",
        "required": True,
        "result": "unavailable",
        "id": str(server.id),
        "agent_id": str(agent.id),
        "name": "srv",
        "action": None,
        "missing_tools": ["crawl", "fetch"],
    }


async def test_a_missing_tool_is_an_item_apart_from_a_switched_off_one(
    db: AsyncSession, remote: Remote
) -> None:
    """The owner refreshes or removes a missing tool; a switched-off one waits for an
    administrator. One item for both showed only the missing-tool text, marked required by
    the switched-off tool."""
    agent, server = await linked(db, lookup=True, fetch=False)
    await switch_off(db, server, "lookup")
    remote.tools = ["lookup"]
    await poll()
    readiness = await assess(db, agent, legacy_service())

    assert servers(readiness) == [("unavailable", False, ["fetch"]), ("unavailable", True, [])]
    assert readiness.overall == "blocked"
    body = readiness_service.present(readiness)
    rows = sorted(
        (i["required"], i.get("missing_tools")) for i in body["items"] if i["kind"] == "mcp_server"
    )
    assert rows == [(False, ["fetch"]), (True, None)]


async def test_a_caller_who_cannot_view_settings_counts_that_server_once(
    db: AsyncSession, remote: Remote
) -> None:
    agent, server = await linked(db, lookup=True, fetch=True)
    await switch_off(db, server, "lookup")
    remote.tools = ["lookup"]
    await poll()
    readiness = await assess(db, agent, legacy_service())
    assert servers(readiness) == [("unavailable", True, []), ("unavailable", True, ["fetch"])]

    body = readiness_service.present(Readiness(readiness.agent, readiness.items, frozenset()))
    assert [i for i in body["items"] if i["kind"] == "mcp_server"] == [
        {"kind": "mcp_server", "count": 1, "required": True, "result": "unavailable"}
    ]
    assert "fetch" not in str(body)


@pytest.mark.parametrize("missing_required", [False, True])
async def test_the_server_count_is_required_when_either_of_its_items_is(
    db: AsyncSession, remote: Remote, missing_required: bool
) -> None:
    """For a caller who cannot view settings (also the 409 ``agent_not_ready`` details), the
    required blocker keeps its row whichever of the server's two items comes first (links
    load in tool id order)."""
    agent, server = await linked(db)
    await link(db, agent, server, "lookup", tool_id=UUID(int=1), required=not missing_required)
    await link(db, agent, server, "fetch", tool_id=UUID(int=2), required=missing_required)
    await switch_off(db, server, "lookup")
    remote.tools = ["lookup"]
    await poll()
    readiness = await assess(db, agent, legacy_service())
    assert [(i.required, i.missing_tools) for i in readiness.items if i.kind == "mcp_server"] == [
        (not missing_required, []),
        (missing_required, ["fetch"]),
    ]

    body = readiness_service.present(Readiness(readiness.agent, readiness.items, frozenset()))
    assert body["overall"] == "blocked"
    assert [i for i in body["items"] if i["kind"] == "mcp_server"] == [
        {"kind": "mcp_server", "count": 1, "required": True, "result": "unavailable"}
    ]


async def test_the_summary_counts_a_server_once_for_both_of_its_items(
    client: AsyncClient, db: AsyncSession, remote: Remote
) -> None:
    """The agent card badge reads these counts ("1개 제외")."""
    agent, server = await linked(db, lookup=False, fetch=False)
    await switch_off(db, server, "lookup")
    remote.tools = ["lookup"]
    await poll()
    readiness = await assess(db, agent, legacy_service())
    assert servers(readiness) == [("unavailable", False, []), ("unavailable", False, ["fetch"])]

    ids = {"agent_ids": [str(agent.id)]}
    response = await client.post("/api/agents/readiness-summary", json=ids)
    assert response.status_code == 200, response.text
    assert response.json() == {
        str(agent.id): {"overall": "limited", "counts": {"ready": 1, "unavailable": 1}}
    }


async def test_a_subagent_linking_the_same_server_still_counts_for_itself(
    db: AsyncSession, remote: Remote
) -> None:
    agent, server = await linked(db, fetch=True)
    child = await add_agent(db, owner=CALLER)
    await link(db, child, server, "crawl", required=True)
    db.add(AgentSubAgentLink(parent_agent_id=agent.id, sub_agent_id=child.id, required=True))
    await db.commit()
    await poll()
    readiness = await assess(db, agent, legacy_service())

    body = readiness_service.present(Readiness(readiness.agent, readiness.items, frozenset()))
    assert [i for i in body["items"] if i["kind"] == "mcp_server"] == [
        {"kind": "mcp_server", "count": 2, "required": True, "result": "unavailable"}
    ]
    assert readiness_service.summary(readiness) == {
        "overall": "blocked",
        "counts": {"ready": 3, "unavailable": 2},
    }


async def test_only_a_successful_poll_says_a_tool_is_gone(
    db: AsyncSession, remote: Remote, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, server = await linked(db, fetch=True)
    agent_id, server_id = agent.id, server.id
    await db.execute(update(McpTool).values(last_seen_at=datetime(2020, 1, 1)))
    await db.commit()
    ready = [("ready", True, [])]
    assert servers(await assess(db, agent_id, legacy_service())) == ready

    remote.tools = ["fetch"]
    await poll()
    monkeypatch.setattr(health_check.mcp_client, "connect_and_list", remote.connect_and_list)
    db.expire_all()
    polled = await db.get(McpServer, server_id)
    assert polled is not None
    await health_check.check_mcp_server(db, server=polled, credential=None)
    await db.commit()
    await db.refresh(polled)
    assert polled.last_pinged_at is not None and polled.health_polled_at is not None
    assert polled.last_pinged_at > polled.health_polled_at
    assert servers(await assess(db, agent_id, legacy_service())) == ready

    remote.error = "401 Unauthorized"
    await poll()
    db.expire_all()
    refused = await db.get(McpServer, server_id)
    assert refused is not None
    assert (refused.status, refused.health_status) == ("auth_needed", "error")
    assert servers(await assess(db, agent_id, legacy_service())) == ready


async def test_a_required_tool_stays_ready_when_its_server_lists_too_much(
    db: AsyncSession, remote: Remote, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, server = await linked(db, search=True)
    remote.tools = ["search"]
    await poll()

    remote.error, remote.status = "too many tools", "tools_too_large"
    await poll()
    assert servers(await assess(db, agent, legacy_service())) == [("ready", True, [])]

    monkeypatch.setattr(health_check.mcp_client, "connect_and_list", remote.connect_and_list)
    await health_check.check_mcp_server(db, server=server, credential=None)
    await db.commit()
    assert servers(await assess(db, agent, legacy_service())) == [("ready", True, [])]


async def test_a_tool_added_after_the_poll_waits_for_the_next_one(
    db: AsyncSession, remote: Remote
) -> None:
    agent, server = await linked(db, search=True)
    remote.tools = ["search"]
    await poll()
    await link(db, agent, server, "fetch", required=True)
    assert servers(await assess(db, agent, legacy_service())) == [("ready", True, [])]

    await poll()
    readiness = await assess(db, agent, legacy_service())
    assert servers(readiness) == [("ready", True, []), ("unavailable", True, ["fetch"])]


async def test_tool_names_are_left_out_for_a_caller_who_cannot_view_settings(
    db: AsyncSession, remote: Remote
) -> None:
    agent, _ = await linked(db, fetch=True)
    await poll()
    readiness = await assess(db, agent, legacy_service())
    body = readiness_service.present(Readiness(readiness.agent, readiness.items, frozenset()))

    counted = {"kind": "mcp_server", "count": 1, "required": True, "result": "unavailable"}
    assert counted in body["items"]
    assert "fetch" not in str(body)


async def test_enforced_runs_refuse_a_required_missing_tool_and_start_an_optional_one(
    db: AsyncSession, remote: Remote, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MDA's ``select_tools`` fails the deployment on any selected tool the server lacks;
    here only a required one refuses the run, and an optional one runs as a stub."""
    blocked, _ = await linked(db, fetch=True)
    limited, _ = await linked(db, fetch=False)
    await poll()
    service = enforce(
        monkeypatch, *runnable(blocked, account=CALLER), *runnable(limited, account=CALLER)
    )
    context = unit_context(CALLER)

    with pytest.raises(AppError) as caught:
        await readiness_gate.require_agent_ready(db, context, blocked.id, authz=service)
    assert caught.value.status == 409 and caught.value.code == "agent_not_ready"
    readiness = await readiness_service.assess_agent(db, service, context, blocked.id)
    body = readiness_service.present(readiness)
    assert caught.value.details == body
    assert [(i["kind"], i.get("missing_tools")) for i in body["items"]] == [
        ("llm_model", None),
        ("mcp_server", ["fetch"]),
    ]
    await readiness_gate.require_agent_ready(db, context, limited.id, authz=service)


@pytest.mark.parametrize(
    ("model", "column"), [(McpServer, "health_polled_at"), (McpTool, "last_seen_at")]
)
async def test_what_the_poll_writes_clears_cached_summaries(
    db: AsyncSession, model: type[McpServer] | type[McpTool], column: str
) -> None:
    agent, server = await linked(db, fetch=True)
    tool_id = await db.scalar(select(McpTool.id).where(McpTool.name == "fetch"))
    key = (None, None, CALLER, agent.id)
    readiness_cache.put(key, {"overall": "ready", "counts": {}})
    async with TestSession() as other:
        row = await other.get(model, server.id if model is McpServer else tool_id)
        assert row is not None
        setattr(row, column, datetime(2030, 1, 1))
        await other.commit()
    assert readiness_cache.get(key) is None
