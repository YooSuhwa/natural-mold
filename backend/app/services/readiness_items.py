"""Per-link 12.1 results for the readiness check (plan 12.1; G-01).

Each link of one agent becomes ``ReadinessItem``s, checked in this order:

* ``no_permission``: the planner denied the link for the 11.1 subject, or it is broken.
* ``unavailable``: tool or MCP tool disabled, MCP server ``unreachable``/``disabled``, an
  MCP tool its server no longer lists (``missing_tools``), skill or subagent row
  gone/archived, model missing or not visible.
* credentials (no decryption): ``shared`` resources use the owner's credential,
  ``per_user`` ones the run account's binding (F-05); a missing, ``auth_needed`` or
  ``expired`` one is ``connect_by_me`` when it is the caller's to connect, else
  ``owner_must_connect``; an inactive system credential (operator-managed) is
  ``unavailable``. A per-user binding the run could not use (F-05 checks) asks
  the caller to connect again.
* otherwise ``ready``.

MCP tool links are reported per server (one item per server and result; the tools a
server no longer lists are an item apart).

``skill_tool`` is a notice, not a link: a usable skill cannot do without a tool that no run
of this agent gives it, because none is attached (``missing_tools``) or the company turned the
attached one off (``blocked_tools``). It is never required, so the agent is ``limited`` and runs
start.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from sqlalchemy import select

from app.authz.connection_pins import profile_for
from app.authz.credential_binding_scope import account_bindings, binding_of, selected_binding
from app.authz.readiness_verdicts import LinkVerdicts
from app.authz.registration_state import registered
from app.authz.tool_definitions import DefinitionPin
from app.credentials.run_resolution import RunCredentialResolver
from app.mcp import review
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.credential import Credential
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.skill import Skill

if TYPE_CHECKING:
    from app.skills.catalog_bindings import Unanswered

Result = Literal["ready", "no_permission", "connect_by_me", "owner_must_connect", "unavailable"]
BLOCKING = frozenset({"no_permission", "owner_must_connect", "unavailable"})
_DOWN_SERVER = frozenset({"unreachable", "timeout", "disabled"})


@dataclass(slots=True)
class ReadinessItem:
    kind: str
    agent_id: UUID
    required: bool
    result: Result
    id: UUID | None = None
    name: str | None = None
    credential: dict[str, Any] | None = None
    action: dict[str, str] | None = field(default=None)
    owner_credential: tuple[UUID, UUID] | None = None
    missing_tools: list[str] = field(default_factory=list)
    blocked_tools: list[str] = field(default_factory=list)
    gap: Unanswered | None = None
    candidates: list[dict[str, str]] | None = None


def _not_listed(tool: Any, server: Any) -> bool:
    """The server's last successful health poll did not list this tool.

    ``mcp_health_poll`` records the sweep's start as ``health_polled_at`` after
    ``review.observe`` stamped ``last_seen_at`` on every tool the server listed, so a listed
    tool is never older than that start. ``last_pinged_at`` cannot anchor this: the daily
    health sweep sets it without stamping tools. A tool added since the poll waits for the
    next one; before any successful poll nothing is known. (The MCP screen's "stale" badge
    is a separate 7-day hint.)
    """
    polled = server.health_polled_at
    if server.health_status != "ok" or polled is None:
        return False
    return (tool.last_seen_at or tool.created_at) < polled


def action_for(result: str, definition_key: str | None) -> dict[str, str] | None:
    if result == "no_permission":
        return {"type": "request_access", "via": "agent_manager"}
    if result == "owner_must_connect":
        return {"type": "notify_owner"}
    if result == "connect_by_me":
        return {"type": "oauth_start" if "oauth" in (definition_key or "") else "connect"}
    return None


def operator_managed(row: Any, credential: Credential | None) -> bool:
    """A platform row's missing credential, or any system credential (``is_system``)."""
    if credential is not None:
        return bool(credential.is_system)
    return bool(row.is_system) and row.org_id is None and row.tenant_id is None


class LinkAssessor:
    def __init__(self, db: Any, authz: Any, agent: Agent, verdicts: LinkVerdicts) -> None:
        self.agent, self.verdicts = agent, verdicts
        self.caller = verdicts.subject.context.user_id
        self.db = db
        self.resolver = RunCredentialResolver(db, verdicts.subject, authz, decided=verdicts.decided)
        self.usable: set[UUID] = set()

    def item(self, kind: str, required: bool, result: Result, row: Any = None) -> ReadinessItem:
        name = getattr(row, "display_name", None) or getattr(row, "name", None)
        rid = getattr(row, "id", None)
        return ReadinessItem(kind, self.agent.id, required, result, rid, name)

    def finish(self, item: ReadinessItem, credential: dict[str, Any] | None) -> ReadinessItem:
        info = dict(credential or {})
        owner_credential = info.pop("owner_credential", None)
        if item.result == "owner_must_connect":
            item.owner_credential = owner_credential
        item.credential = info if credential is not None and item.result != "ready" else None
        key = info.get("definition_key")
        item.action = action_for(item.result, key)
        if item.credential is not None and (item.result != "connect_by_me" or key is None):
            item.credential = {k: v for k, v in item.credential.items() if k != "definition_key"}
        return item

    async def credential(self, row: Any, kind: str) -> tuple[Result, dict[str, Any] | None]:
        """The resource's credential state for the run account (no decryption)."""
        if row.credential_mode == "per_user":
            account = self.verdicts.subject.account_user_id
            credential = await self.db.scalar(
                select(Credential)
                .join(Binding, Binding.credential_id == Credential.id)
                .where(account_bindings(self.verdicts.subject.context, account))
                .where(binding_of(kind, row.id), selected_binding(profile_for(kind, row.id)))
            )
            status = "missing" if credential is None else credential.status
            if status == "active" and await self.resolver.bound(row, kind) is None:
                status = "unusable"
        else:
            if row.credential_id is None:
                return "ready", None
            credential = row.credential
            account = self.verdicts.subject.account_user_id if row.is_system else row.user_id
            status = "missing" if credential is None else credential.status
        info = {
            "mode": row.credential_mode,
            "status": status,
            "definition_key": row.credential_definition_key
            or getattr(credential, "definition_key", None),
        }
        if credential is not None and credential.user_id == self.caller:
            info["credential_id"] = str(credential.id)
        elif credential is not None and credential.tenant_id is not None:
            info["owner_credential"] = (credential.id, credential.tenant_id)
        if status == "active":
            return "ready", info
        if row.credential_mode != "per_user" and operator_managed(row, credential):
            return "unavailable", None
        return ("connect_by_me" if account == self.caller else "owner_must_connect"), info

    async def model(self, *, misplaced: bool) -> ReadinessItem:
        """``misplaced``: the run would stop at the connected key (another provider's)."""
        model = self.agent.model
        item = self.item("llm_model", True, "ready", model)
        if model is None or not model.is_visible:
            item.result = "unavailable"
        elif self.verdicts.model_denied:
            item.result = "no_permission"
        info = None
        credential = self.agent.llm_credential
        if (
            item.result == "ready"
            and credential is not None
            and (credential.status != "active" or misplaced)
        ):
            if credential.is_system:
                item.result = "unavailable"
                return self.finish(item, None)
            mine = credential.user_id == self.caller
            item.result = "connect_by_me" if mine else "owner_must_connect"
            info = {
                "mode": "shared",
                "status": "unusable" if credential.status == "active" else credential.status,
            }
            if not mine and not misplaced and credential.tenant_id is not None:
                info["owner_credential"] = (credential.id, credential.tenant_id)
        item = self.finish(item, info)
        if misplaced and info is not None:
            item.action = {"type": "choose_model_key"}
        return item

    async def tool(self, link: Any) -> ReadinessItem:
        tool = link.tool
        required = self.verdicts.required_of("tool", link.tool_id, link.required)
        item = self.item("tool", required, "ready", tool)
        item.id = item.id or link.tool_id
        info = None
        if self.verdicts.reason("tool", link.tool_id):
            item.result = "no_permission"
        elif tool is None or not tool.enabled or not registered(tool):
            item.result = "unavailable"
        else:
            item.result, info = await self.credential(tool, "tool")
            if item.result == "ready":
                self.usable.add(tool.id)
        return self.finish(item, info)

    def skill(self, link: Any) -> ReadinessItem:
        required = self.verdicts.required_of("skill", link.skill_id, link.required)
        item = self.item("skill", required, "ready", link.skill)
        item.id = item.id or link.skill_id
        if self.verdicts.reason("skill", link.skill_id):
            item.result = "no_permission"
        elif link.skill is None:
            item.result = "unavailable"
        return self.finish(item, None)

    def middlewares(self) -> list[ReadinessItem]:
        """Configured middleware that does not run as stored (not links: no id).

        A skipped one (disabled or unknown type) is optional, so the agent is ``limited``; one
        that fails the run is required, so it is ``blocked`` before the run starts.
        """
        from app.agent_runtime.middleware_registry import MIDDLEWARE_REGISTRY, run_blocker

        provider = getattr(self.agent.model, "provider", None)
        items: list[ReadinessItem] = []
        for config in self.agent.middleware_configs or []:
            middleware_type = str(config.get("type") or "")
            blocker = run_blocker(middleware_type, provider, config.get("params"))
            if blocker is None:
                continue
            name = MIDDLEWARE_REGISTRY.get(middleware_type, {}).get("display_name")
            item = ReadinessItem(
                "middleware",
                self.agent.id,
                blocker == "fails",
                "unavailable",
                None,
                name or middleware_type,
            )
            items.append(self.finish(item, None))
        return items

    def sub_agent(self, link: Any) -> ReadinessItem:
        child = link.sub_agent
        required = self.verdicts.required_of("agent", link.sub_agent_id, link.required)
        item = self.item("sub_agent", required, "ready", child)
        item.id = item.id or link.sub_agent_id
        if self.verdicts.reason("agent", link.sub_agent_id):
            item.result = "no_permission"
        elif child is None or child.archived_at is not None:
            item.result = "unavailable"
        return self.finish(item, None)

    async def mcp_servers(self) -> list[ReadinessItem]:
        """One item per (server, result); ``required`` when any of its links is.

        The tools the server no longer lists are an item of their own: the agent's owner
        fixes them (``missing_tools``), while a tool unavailable for another reason waits
        for an administrator, so each keeps its own text and ``required``.
        """
        grouped: dict[tuple[UUID, str, bool], ReadinessItem] = {}
        states: dict[UUID, tuple[Result, dict[str, Any] | None]] = {}
        for link in self.agent.mcp_tool_links:
            mcp_tool = link.mcp_tool
            server = getattr(mcp_tool, "server", None)
            info = None
            missing = False
            if self.verdicts.reason("mcp_tool", link.mcp_tool_id):
                result: Result = "no_permission"
            elif (
                server is None
                or not review.is_usable(mcp_tool)
                or not registered(server)
                or server.status in _DOWN_SERVER
            ):
                result = "unavailable"
            elif _not_listed(mcp_tool, server):
                result, missing = "unavailable", True
            else:
                if server.id not in states:
                    states[server.id] = await self.credential(server, "mcp_server")
                result, info = states[server.id]
                if result == "ready":
                    self.usable.add(mcp_tool.id)
            required = self.verdicts.required_of("mcp_tool", link.mcp_tool_id, link.required)
            key = (server.id if server is not None else link.mcp_tool_id, result, missing)
            if key in grouped:
                grouped[key].required = grouped[key].required or required
            else:
                item = self.item("mcp_server", required, result, server)
                item.id = key[0]
                grouped[key] = self.finish(item, info)
            if missing:
                grouped[key].missing_tools.append(mcp_tool.name)
        return list(grouped.values())

    async def skill_tools(self, skills: Iterable[Skill]) -> list[ReadinessItem]:
        """One item per tool a usable skill cannot do without and the agent does not give it.

        Judged after ``tool`` and ``mcp_servers``, on the links as a run describes them.
        Moldy's own agent and hidden ones take no tools from the settings screen."""
        from app.skills.catalog_bindings import unanswered_tools, without_blocked

        declaring = [
            skill for skill in skills if (skill.execution_profile or {}).get("tool_dependencies")
        ]
        standard = self.agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD
        if not declaring or not standard or self.agent.is_moldy_managed:
            return []
        context = self.verdicts.subject.context
        linked, unusable = self._linked_tools(context.tenant_id)
        profile = self.agent.runtime_profile
        usable, blocked = await without_blocked(self.db, context, profile, linked)
        items = []
        for skill in declaring:
            for gap in await unanswered_tools(self.db, context, skill, usable, unusable, blocked):
                item = self.item("skill_tool", False, "unavailable", skill)
                tool = gap.dependency
                names = [tool.mcp.tool if tool.mcp else tool.definition_key or ""]
                if gap.blocked:
                    item.blocked_tools = names
                else:
                    item.missing_tools, item.gap = names, gap
                items.append(item)
        return items

    def _linked_tools(self, tenant: UUID) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The linked tools as a run describes them: the ones it can use, then the others."""
        from app.skills.catalog_bindings import mcp_config, tool_config

        usable: list[dict[str, Any]] = []
        unusable: list[dict[str, Any]] = []
        for link in self.agent.tool_links:
            if (tool := link.tool) is None:
                continue
            config = tool_config(tool)
            if tool.id in self.usable:
                pin = DefinitionPin.function(tenant, tool, link.required)
                usable.append(config | pin.fields())
            else:
                unusable.append(config)
        for link in self.agent.mcp_tool_links:
            remote = link.mcp_tool
            if remote is None or (server := remote.server) is None:
                continue
            config = mcp_config(remote, server)
            if remote.id in self.usable:
                pin = DefinitionPin.mcp(tenant, remote, server, link.required)
                usable.append(config | pin.fields())
            else:
                unusable.append(config)
        return usable, unusable


__all__ = ["BLOCKING", "LinkAssessor", "ReadinessItem", "Result", "action_for"]
