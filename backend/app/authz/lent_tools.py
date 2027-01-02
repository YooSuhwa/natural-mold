"""Tools and MCP servers someone else lends to a run: may the run still use them?"""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import ColumnElement, and_, not_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.agent_runtime.identity import AgentRunIdentity, AgentRunSource
from app.authz import denials
from app.authz.attach_candidates import ATTACH_PERMISSIONS
from app.authz.client import AuthzUnavailable
from app.authz.conversation_agent_checks import current_authz
from app.authz.execution_pins import ResourcePin
from app.authz.org_context import OrgContext
from app.authz.run_decisions import batch_decide
from app.authz.tool_definitions import DefinitionPin
from app.credentials.run_subject import subject_for_agent
from app.error_codes import agent_not_found
from app.models.agent import Agent
from app.models.execution_contract import Participant
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.tool import Tool

_KINDS = {"tool": "tool", "mcp": "mcp_tool"}


def _platform(row: type[Tool] | type[McpServer]) -> ColumnElement[bool]:
    """Installed for everyone; its ``user_id``, if any, is the operator who set it up."""
    return and_(row.is_system.is_(True), row.org_id.is_(None), row.tenant_id.is_(None))


async def permitted_lenders(
    db: AsyncSession,
    ctx: OrgContext,
    actor: Participant,
    pins: Collection[DefinitionPin],
    *,
    ask: bool,
) -> dict[UUID, UUID]:
    """The owner of each pinned tool the run account does not own, by tool id.

    Raises when the run may not use one of them any more; without ``ask`` only the owners
    are read, for a caller that holds locks. Where permissions are not enforced nobody lends.
    """
    wanted: dict[str, set[UUID]] = {kind: set() for kind in _KINDS}
    for pin in pins:
        if pin.kind in wanted:
            wanted[pin.kind].add(pin.resource_id)
    owners = {
        "tool": select(Tool.id, Tool.user_id).where(
            Tool.id.in_(wanted["tool"]), not_(_platform(Tool))
        ),
        "mcp": select(McpTool.id, McpServer.user_id)
        .join(McpServer, McpServer.id == McpTool.server_id)
        .where(McpTool.id.in_(wanted["mcp"]), not_(_platform(McpServer))),
    }
    lenders: dict[UUID, UUID] = {}
    asked: list[tuple[str, str]] = []
    authz = current_authz()
    for kind, query in owners.items():
        if not wanted[kind]:
            continue
        name = _KINDS[kind]
        for tool_id, owner in await db.execute(query):
            if owner is None or owner == actor.credential_subject_user_id:
                continue
            if not authz.enforces(name):
                continue
            lenders[tool_id] = owner
            asked.append((ATTACH_PERMISSIONS[name], f"{name}:{tool_id}"))
    if not asked or not ask:
        return lenders
    agent = await db.scalar(
        select(Agent).where(Agent.id == actor.actor_agent_id).options(lazyload("*"))
    )
    if agent is None or actor.credential_subject_user_id is None:
        raise agent_not_found()
    identity = AgentRunIdentity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        caller_user_id=actor.caller_user_id,
        credential_subject_user_id=actor.credential_subject_user_id,
        identity_mode=agent.identity_mode,
        runtime_name=agent.runtime_name,
        source=AgentRunSource.require(actor.run_source.lower()),
    )
    try:
        answers = await batch_decide(
            authz, subject_for_agent(agent, ctx, identity).principal, asked
        )
    except AuthzUnavailable as error:
        raise denials.authz_unavailable() from error
    if not all(answers.values()):
        raise denials.permission_required("can_use", request_access=False)
    return lenders


def key_owner(
    pin: ResourcePin, lenders: dict[UUID, UUID], account: UUID, *, again: bool
) -> UUID | None:
    """Whose personal key the run may use for this tool: the lender's only when they set it.
    None for anyone's: read ``again``, no key is used, and the tool may have moved since."""
    if pin.mode != "shared" or pin.definition is None:
        return account
    return None if again else lenders.get(pin.definition.resource_id, account)
