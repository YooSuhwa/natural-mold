"""A run asks again, at each of its boundaries, for the tools someone else lends it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.authz.client import AuthzUnavailable
from app.authz.execution_access import Pins, check_access
from app.authz.execution_pins import ResourcePin
from app.authz.service import AuthzService
from app.authz.tool_definitions import DefinitionPin
from app.models.agent import Agent
from app.models.execution_contract import Participant
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool import AgentToolLink, Tool
from tests.authz.authz_service_testkit import RecordingClient
from tests.authz.d04_support import add_server, add_tool
from tests.authz.e01_support import add_credential, seed
from tests.authz.f05_support import CALLER, OWNER
from tests.authz.g01_support import enforce
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import make_user
from tests.execution_contract.test_access import running
from tests.execution_contract.test_effects import owned
from tests.test_team_messages import members

CTX = unit_context(CALLER)
ACTIONS = ("prepare", "model", "send", "resume", "publish")
Kind = Literal["tool", "mcp"]


async def _lent(
    db: AsyncSession, kind: Kind, *, mode: str = "fixed", key_of: UUID = OWNER, keyed: bool = True
) -> tuple[Participant, Pins, tuple[str, str, str], Tool | McpServer]:
    """The caller's run with a tool of ``OWNER``, and the permission it needs."""
    _, actor = await running(db)
    await seed(db)
    agent = await db.get_one(Agent, actor.actor_agent_id)
    agent.identity_mode = mode
    key = await add_credential(db, owner=key_of)
    row, asked, pinned = await _linked(db, agent, kind)
    row.credential_mode = "shared"
    row.credential_id = key.id if keyed else None
    await db.commit()
    definition = pinned()
    pin = ResourcePin(
        key.id,
        key.connection_revision,
        "tool" if kind == "tool" else "mcp_server",
        row.id,
        "shared",
        definition,
    )
    who = f"agent:{agent.id}" if mode == "fixed" else f"user:{CALLER}"
    await db.commit()
    return actor, Pins(CTX, (pin if keyed else definition,)), (who, *asked), row


async def _linked(
    db: AsyncSession, agent: Agent, kind: Kind
) -> tuple[Tool | McpServer, tuple[str, str], Callable[[], DefinitionPin]]:
    """A tool of ``OWNER`` on the agent, its permission, and its pin once it is saved."""
    if kind == "tool":
        tool = await add_tool(db, owner=OWNER)
        db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
        return (
            tool,
            ("can_use", f"tool:{tool.id}"),
            lambda: DefinitionPin.function(CTX.tenant_id, tool, False),
        )
    server, mcp_tool = await add_server(db, owner=OWNER)
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    return (
        server,
        ("can_invoke", f"mcp_tool:{mcp_tool.id}"),
        lambda: DefinitionPin.mcp(CTX.tenant_id, mcp_tool, server, False),
    )


async def _codes(db: AsyncSession, participant: UUID, pins: Pins) -> set[str]:
    codes = set()
    for action in ACTIONS:
        codes.add((await check_access(db, participant, action, pins)).code)
        await db.rollback()
    return codes


@pytest.mark.parametrize("keyed", [True, False])
@pytest.mark.parametrize("mode", ["fixed", "per_user"])
@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_lent_tool_runs_while_it_is_permitted_and_stops_once_it_is_not(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: Kind, mode: str, keyed: bool
) -> None:
    actor, pins, permission, _ = await _lent(db, kind, mode=mode, keyed=keyed)
    participant = actor.participant_id
    enforce(monkeypatch, permission)
    assert await _codes(db, participant, pins) == {"allow"}
    enforce(monkeypatch)
    assert await _codes(db, participant, pins) == {"denied"}


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_report_made_with_a_lent_tool_is_read_again_only_while_it_is_permitted(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    actor, pins, permission, row = await _lent(db, kind, mode="per_user")
    participant = actor.participant_id

    async def read_again() -> str:
        decision = await check_access(db, participant, "publish", pins, again=True)
        await db.rollback()
        return decision.code

    enforce(monkeypatch, permission)
    assert await read_again() == "allow"
    row.user_id = (await make_user(db)).id
    await db.commit()
    assert await read_again() == "allow"
    enforce(monkeypatch)
    assert await read_again() == "denied"


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_lent_tool_is_refused_where_permissions_are_not_enforced(
    db: AsyncSession, kind: Kind
) -> None:
    actor, pins, _, _ = await _lent(db, kind)
    assert await _codes(db, actor.participant_id, pins) == {"denied"}


@pytest.mark.parametrize("kind", ["tool", "mcp"])
async def test_a_lent_tool_never_runs_with_the_key_of_someone_who_does_not_own_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    actor, pins, permission, _ = await _lent(db, kind, key_of=CALLER)
    enforce(monkeypatch, permission)
    assert await _codes(db, actor.participant_id, pins) == {"denied"}


async def test_a_lent_tool_that_asks_each_person_to_connect_never_uses_its_owners_key(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.f05_support import bind

    actor, pins, permission, tool = await _lent(db, "tool")
    participant = actor.participant_id
    (pin,) = pins.credentials
    assert isinstance(pin, ResourcePin) and isinstance(tool, Tool)
    tool.credential_mode, key = "per_user", await add_credential(db, owner=OWNER)
    await bind(db, CALLER, "tool", tool.id, key)
    definition = DefinitionPin.function(CTX.tenant_id, tool, False)
    bound = ResourcePin(key.id, key.connection_revision, "tool", tool.id, "per_user", definition)
    enforce(monkeypatch, permission)
    await db.commit()
    assert await _codes(db, participant, Pins(CTX, (bound,))) == {"denied"}


async def test_a_lent_tool_waits_while_its_permission_cannot_be_asked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor, pins, permission, _ = await _lent(db, "tool")
    participant = actor.participant_id
    enforce(monkeypatch, permission)

    async def unreachable(*_a: Any, **_k: Any) -> Any:
        raise AuthzUnavailable("batch_check")

    monkeypatch.setattr(RecordingClient, "batch_check", unreachable)
    assert runtime._current is not None
    assert await _codes(db, participant, pins) == {"held"}


@pytest.mark.parametrize("enforced", [True, False])
async def test_an_mcp_server_installed_for_everyone_is_not_lent_by_its_operator(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, enforced: bool
) -> None:
    """Who may use it is decided when the run starts, with the run account."""
    actor, _, _, server = await _lent(db, "mcp", keyed=False)
    participant = actor.participant_id
    server.is_system, server.org_id, server.tenant_id = True, None, None
    await db.commit()
    mcp_tool = await db.scalar(select(McpTool).where(McpTool.server_id == server.id))
    assert mcp_tool is not None and isinstance(server, McpServer)
    pins = Pins(CTX, (DefinitionPin.mcp(CTX.tenant_id, mcp_tool, server, False),))
    await db.commit()
    if enforced:
        enforce(monkeypatch)
    assert await _codes(db, participant, pins) == {"allow"}


async def test_a_team_step_that_holds_locks_never_asks_for_a_lent_tool(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, enable_team_messaging: None
) -> None:
    run, actor, fence = await owned(db)
    run.run_source = "CHAT"
    await seed(db)
    agent = await db.get_one(Agent, run.agent_id)
    agent.identity_mode = "fixed"
    _, asked, pinned = await _linked(db, agent, "tool")
    await db.commit()
    client = RecordingClient(allowed=frozenset({(f"agent:{agent.id}", *asked)}))
    monkeypatch.setattr(runtime, "_current", AuthzService(client, mode="enforce"))
    participant, pins = actor.participant_id, Pins(CTX, (pinned(),))
    client.unavailable = True

    [lead] = await members(db, run, actor, fence, 0, pins.credentials, child_credentials=())
    _, sender = await lead.begin(db)
    assert sender.participant.participant_id == participant
    await db.rollback()
    assert (await check_access(db, participant, "send", pins)).code == "held"
