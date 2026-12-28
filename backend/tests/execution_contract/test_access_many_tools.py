"""A run asks for its permission again at each boundary, for all the tools of the agent."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, check_access
from app.authz.execution_pins import ResourcePin
from app.authz.org_context import OrgContext
from app.authz.tool_definitions import DefinitionPin
from app.models.authz import ResourceGrant
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import AgentToolLink, Tool
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.execution_contract.test_access import running

CTX = unit_context(TEST_USER_ID)


@dataclass
class Attached:
    tool: Tool | McpTool
    link: AgentToolLink | AgentMcpToolLink
    pin: ResourcePin
    server: McpServer | None = None
    binding: ResourceCredentialBinding | None = None


def _owned(ctx: OrgContext) -> dict[str, UUID]:
    return {"user_id": ctx.user_id, "org_id": ctx.org_id, "tenant_id": ctx.tenant_id}


def _account(ctx: OrgContext, name: str) -> Credential:
    return Credential(
        **_owned(ctx), id=uuid4(), definition_key="t", name=name, data_encrypted="x", key_id="k"
    )


async def attach_functions(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, count: int
) -> list[Attached]:
    """Each person uses their own account for these."""
    account = _account(ctx, "일정 계정")
    db.add(account)
    await db.flush()
    made = []
    for number in range(count):
        tool = Tool(
            **_owned(ctx),
            id=uuid4(),
            definition_key="http_request",
            name=f"일정 {number}",
            parameters={},
            credential_mode="per_user",
        )
        binding = ResourceCredentialBinding(
            **_owned(ctx), resource_type="tool", resource_id=tool.id, credential_id=account.id
        )
        link = AgentToolLink(agent_id=agent_id, tool_id=tool.id, call_name=f"calendar_{number}")
        db.add_all([tool, binding])
        await db.flush()
        db.add(link)
        await db.flush()
        pin = ResourcePin(
            account.id,
            account.connection_revision,
            "tool",
            tool.id,
            "per_user",
            DefinitionPin.function(ctx.tenant_id, tool, link.required),
        )
        made.append(Attached(tool, link, pin, binding=binding))
    return made


async def attach_remote(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, count: int
) -> list[Attached]:
    """One server with one account for everyone."""
    account = _account(ctx, "이슈 계정")
    server = McpServer(
        **_owned(ctx),
        id=uuid4(),
        name="이슈",
        transport="streamable_http",
        url="https://mcp.example.test",
        credential_id=account.id,
    )
    db.add(account)
    await db.flush()
    db.add(server)
    await db.flush()
    made = []
    for number in range(count):
        tool = McpTool(id=uuid4(), server_id=server.id, name=f"issue_{number}", input_schema={})
        link = AgentMcpToolLink(agent_id=agent_id, mcp_tool_id=tool.id, call_name=tool.name)
        db.add(tool)
        await db.flush()
        db.add(link)
        await db.flush()
        pin = ResourcePin(
            account.id,
            account.connection_revision,
            "mcp_server",
            server.id,
            "shared",
            DefinitionPin.mcp(ctx.tenant_id, tool, server, link.required),
        )
        made.append(Attached(tool, link, pin, server=server))
    return made


KINDS = {"tool": attach_functions, "mcp": attach_remote}


@contextmanager
def _statements():
    seen: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", note)


@pytest.mark.parametrize("kind", KINDS)
async def test_hundreds_of_tools_take_no_more_questions_than_one(
    db: AsyncSession, kind: str
) -> None:
    _, actor = await running(db)
    assert actor.actor_agent_id
    tools = await KINDS[kind](db, CTX, actor.actor_agent_id, 30)
    participant = actor.participant_id
    await db.commit()
    asked = []
    for pinned in (tools[:1], tools):
        with _statements() as seen:
            pins = Pins(CTX, tuple(tool.pin for tool in pinned))
            assert (await check_access(db, participant, "model", pins)).allowed
        await db.commit()
        asked.append(len(seen))
    assert asked[0] == asked[1]


def _set(target: str, **values: Any) -> Callable[[Attached], None]:
    def change(tool: Attached) -> None:
        for name, value in values.items():
            setattr(getattr(tool, target), name, value)

    return change


@pytest.mark.parametrize(
    ("kind", "change", "code"),
    [
        ("tool", _set("tool", description="다른 일을 합니다"), "stale"),
        ("tool", _set("tool", enabled=False), "stale"),
        ("tool", _set("tool", registration_state="pending"), "stale"),
        ("tool", _set("link", required=True), "stale"),
        ("tool", _set("link", link_status="broken"), "stale"),
        ("tool", _set("binding", is_default=False), "denied"),
        ("mcp", _set("tool", approved_fingerprint="f" * 64), "stale"),
        ("mcp", _set("tool", enabled=False), "stale"),
        ("mcp", _set("tool", review_state="pending"), "stale"),
        ("mcp", _set("link", link_status="broken"), "stale"),
        ("mcp", _set("server", url="https://other.example.test"), "stale"),
        ("mcp", _set("server", registration_state="pending"), "stale"),
    ],
)
async def test_one_changed_tool_among_many_stops_the_run(
    db: AsyncSession, kind: str, change: Callable[[Attached], None], code: str
) -> None:
    _, actor = await running(db)
    assert actor.actor_agent_id
    tools = await KINDS[kind](db, CTX, actor.actor_agent_id, 5)
    pins = Pins(CTX, tuple(tool.pin for tool in tools))
    participant = actor.participant_id
    await db.commit()
    assert (await check_access(db, participant, "model", pins)).allowed
    await db.commit()
    change(tools[3])
    await db.commit()
    assert (await check_access(db, participant, "model", pins)).code == code


async def test_a_tool_the_person_is_blocked_from_stops_the_run(db: AsyncSession) -> None:
    _, actor = await running(db)
    assert actor.actor_agent_id
    tools = await attach_remote(db, CTX, actor.actor_agent_id, 5)
    pins = Pins(CTX, tuple(tool.pin for tool in tools))
    db.add(
        ResourceGrant(
            org_id=CTX.org_id,
            tenant_id=CTX.tenant_id,
            resource_type="mcp_tool",
            resource_id=tools[3].tool.id,
            relation="blocked",
            principal_type="user",
            principal_id=CTX.user_id,
        )
    )
    participant = actor.participant_id
    await db.commit()
    assert (await check_access(db, participant, "model", pins)).code == "stale"


async def test_each_person_uses_the_account_the_run_was_given(db: AsyncSession) -> None:
    _, actor = await running(db)
    assert actor.actor_agent_id
    tools = await attach_functions(db, CTX, actor.actor_agent_id, 5)
    pins = Pins(CTX, tuple(tool.pin for tool in tools))
    other = _account(CTX, "다른 계정")
    db.add(other)
    participant = actor.participant_id
    await db.commit()
    assert tools[3].binding
    tools[3].binding.credential_id = other.id
    await db.commit()
    assert (await check_access(db, participant, "model", pins)).code == "denied"
