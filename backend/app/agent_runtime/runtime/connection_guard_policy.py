"""What ``ConnectionGuardMiddleware`` checks for one run (plan 11.2, 11.4; F-07).

Built once per agent graph from the run's ``RuntimeAccessPlan`` (F-06) and the bound
LangChain tools — no secret values:

* ``denied``: names of the tools whose links the plan excluded (``permission_required``),
* ``guarded``: every bound tool that carries a credential, with the ids the guard needs
  to re-read the credential's status before the call and to build the 11.5 item,
* ``checks``: the FGA decision re-made before each credentialed call on a row the
  run account does not own (the plan decided it once; 11.4 "자격 증명이 실리는 호출은
  항상 새로 판정").

The guard is installed (``connection_guard.with_connection_guard``) only while run types
are enforced; legacy and shadow runs keep their graph byte-identical.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from langchain_core.tools import BaseTool
from sqlalchemy import select

from app.authz.attach_candidates import ATTACH_PERMISSIONS
from app.authz.client import AuthzUnavailable
from app.authz.conversation_agent_checks import current_authz
from app.authz.credential_binding_scope import available_profile
from app.authz.principal import Principal
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.authz.service import AuthzService
from app.database import SessionTenant, async_session, tenant_session
from app.models.credential import Credential
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class GuardedTool:
    name: str
    resource_type: str
    resource_name: str
    credential_id: str
    credential_mode: str
    tenant_id: str | None
    resource_id: str | None = None
    account_user_id: str | None = None
    profile_id: str | None = None


@dataclass(frozen=True, slots=True)
class CredentialState:
    status: str
    user_id: str | None
    definition_key: str
    bound: bool | None = None


GuardMode = Literal["interrupt", "raise", "refuse"]


StateReader = Callable[[Sequence[GuardedTool]], Awaitable[Mapping[str, CredentialState]]]
"""Reads the current state of each guarded tool's credential, keyed by tool name.

Keyed per tool, not per credential: one per-user credential can be bound to one server
and not to another, so ``bound`` belongs to the tool's own resource (plan 1-A11).
"""
Recheck = Callable[[], Awaitable[bool | None]]


type _BindingKey = tuple[str, str, str, str | None, str | None]


def _binding_key(tool: GuardedTool) -> _BindingKey:
    return (
        tool.credential_id,
        tool.resource_type,
        str(tool.resource_id),
        tool.account_user_id,
        tool.profile_id,
    )


async def read_credential_states(tools: Sequence[GuardedTool]) -> dict[str, CredentialState]:
    """Current status of each tool's credential, by tool name (one session per company).

    A credential the session cannot see (no tenant, row gone, RLS) is simply absent:
    the guard then skips its pre-check and the leaf call fails closed.
    """

    by_tenant: dict[str, list[GuardedTool]] = defaultdict(list)
    for tool in tools:
        if tool.tenant_id:
            by_tenant[tool.tenant_id].append(tool)
    states: dict[str, CredentialState] = {}
    for tenant_id, group in by_tenant.items():
        ids = {uuid.UUID(tool.credential_id) for tool in group}
        per_user = {uuid.UUID(t.credential_id) for t in group if t.credential_mode == "per_user"}
        async with tenant_session(SessionTenant(uuid.UUID(tenant_id)), maker=async_session) as db:
            rows = await db.execute(
                select(
                    Credential.id, Credential.status, Credential.user_id, Credential.definition_key
                ).where(Credential.id.in_(ids))
            )
            found = {str(cid): (status, uid, key) for cid, status, uid, key in rows}
            bindings: set[_BindingKey] = set()
            if per_user:
                bound = await db.execute(
                    select(
                        Binding.credential_id,
                        Binding.resource_type,
                        Binding.resource_id,
                        Binding.user_id,
                        Binding.profile_id,
                        Binding.is_default,
                    ).where(Binding.credential_id.in_(per_user), available_profile())
                )
                for credential, kind, resource, user, profile, default in bound:
                    key = (str(credential), kind, str(resource), str(user))
                    if profile:
                        bindings.add((*key, str(profile)))
                    if default:
                        bindings.add((*key, None))
        for tool in group:
            if tool.credential_id not in found:
                continue
            status, uid, key = found[tool.credential_id]
            bound_now = (
                _binding_key(tool) in bindings if tool.credential_mode == "per_user" else None
            )
            states[tool.name] = CredentialState(status, str(uid) if uid else None, key, bound_now)
    return states


@dataclass(frozen=True, slots=True)
class ConnectionGuardPolicy:
    mode: GuardMode
    denied: Mapping[str, str] = field(default_factory=dict)
    guarded: Mapping[str, GuardedTool] = field(default_factory=dict)
    checks: Mapping[str, Recheck] = field(default_factory=dict)
    actor_user_id: str | None = None
    read_states: StateReader = read_credential_states
    notify_connection_owners: bool = True
    resources: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    """Tool name -> ``(resource type, id)`` for every configured tool, credentialed or not."""
    missing_profiles: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    prepared_at: datetime = field(default_factory=lambda: datetime.now(UTC).replace(tzinfo=None))
    """Built right after the run read its credentials: a credential changed since then (another
    run's refresh, a reconnect) is not the one a later 401 refused."""

    @property
    def interactive(self) -> bool:
        return self.mode == "interrupt"


def _safe_name(raw: str, fallback: str) -> str:
    from app.agent_runtime.tool_factory import _safe_tool_name

    return _safe_tool_name(raw, fallback=fallback)


def _config_for(tool: BaseTool, configs: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    from app.tool_gateway.registry import stored_name
    from app.tools.keys import ref_of

    ref = ref_of(tool)
    for config in configs:
        if config.get("definition_key") == "provider":
            if ref.key == config.get("resource_key"):
                return config
            continue
        if name := stored_name(config):
            key = (
                f"mcp:{config['mcp_tool_id']}"
                if config.get("mcp_tool_id")
                else f"tool:{config.get('tool_id')}"
            )
            if name == tool.name and ref.key == key:
                return config
        elif config.get("mcp_tool_id") and ref.key == f"mcp:{config['mcp_tool_id']}":
            return config
    auth = getattr(tool, "_auth_context", None)
    if auth is not None:
        original = getattr(getattr(tool, "_original_tool", None), "name", tool.name)
        for config in configs:
            if stored_name(config):
                continue
            name = config.get("mcp_tool_name", config.get("name"))
            if config.get("mcp_server_id") == auth.server_id and name in (original, tool.name):
                return config
        return None
    for config in configs:
        if stored_name(config) or config.get("mcp_server_url"):
            continue
        fallback = str(config.get("definition_key") or "tool")
        if _safe_name(str(config.get("name") or ""), fallback) == tool.name:
            return config
    return None


def _resource_of(config: Mapping[str, Any]) -> tuple[str, str] | None:
    if config.get("definition_key") == "provider" and config.get("resource_key"):
        return ("provider", str(config["resource_key"]))
    if config.get("mcp_server_url"):
        found = config.get("mcp_server_id")
        return ("mcp_server", str(found)) if found else None
    found = config.get("tool_id")
    return ("tool", str(found)) if found else None


def _guarded(tool: BaseTool, config: Mapping[str, Any]) -> GuardedTool | None:
    if not config.get("credential_id"):
        return None
    mcp = bool(config.get("mcp_server_url"))
    return GuardedTool(
        name=tool.name,
        resource_type="mcp_server" if mcp else "tool",
        resource_name=str(config.get("mcp_server_name") or config.get("name") or tool.name),
        credential_id=str(config["credential_id"]),
        credential_mode=(
            "per_user"
            if config.get("credential_mode") == "per_user" or config.get("profile_id")
            else "shared"
        ),
        tenant_id=str(config["tenant_id"]) if config.get("tenant_id") else None,
        resource_id=config.get("mcp_server_id") if mcp else config.get("tool_id"),
        account_user_id=config.get("credential_subject_user_id"),
        profile_id=config.get("profile_id"),
    )


def _denied_names(plan: RuntimeAccessPlan) -> dict[str, str]:
    """Names of excluded tools, from the plan's exclusions (never the agent's relationships)."""
    names: dict[str, str] = {}
    for item in plan.excluded:
        if item.name is None:
            continue
        if item.kind == "tool":
            safe = _safe_name(item.name, item.definition_key or "tool")
            names[item.name] = names[safe] = "permission_required"
        elif item.kind == "mcp_tool":
            names[item.name] = "permission_required"
    return names


def _recheck(authz: AuthzService, principal: Principal, kind: str, obj: str) -> Recheck:
    permission = ATTACH_PERMISSIONS.get(kind, "can_use")

    async def check() -> bool | None:
        try:
            answers = await authz.batch_check(principal, [(permission, obj)])
        except AuthzUnavailable:
            return None
        return bool(answers.get((permission, obj)))

    return check


def _checks(plan: RuntimeAccessPlan, matched: Mapping[str, Mapping[str, Any]]) -> dict:
    authz, subject = current_authz(), plan.subject
    checks: dict[str, Recheck] = {}
    for name, config in matched.items():
        mcp_id = config.get("mcp_tool_id")
        kind, rid = ("mcp_tool", mcp_id) if mcp_id else ("tool", config.get("tool_id"))
        obj = f"{kind}:{rid}"
        if rid and obj in plan.decided:
            checks[name] = _recheck(authz, subject.principal, kind, obj)
    return checks


def build_connection_guard_policy(
    cfg: Any, tools: Sequence[BaseTool], *, mode: GuardMode
) -> ConnectionGuardPolicy:
    configs = list(cfg.tools_config or ())
    guarded: dict[str, GuardedTool] = {}
    matched: dict[str, Mapping[str, Any]] = {}
    resources: dict[str, tuple[str, str]] = {}
    missing_profiles: dict[str, dict[str, Any]] = {}
    for tool in tools:
        config = _config_for(tool, configs)
        if config is not None and (found := _resource_of(config)) is not None:
            resources[tool.name] = found
            if found[0] == "provider" and (
                not config.get("profile_id") or config.get("connection_required")
            ):
                missing_profiles[tool.name] = {
                    "resource_type": "provider",
                    "resource_id": found[1],
                    "resource_name": config["name"],
                    "definition_key": config["provider_definition_key"],
                    "tool_names": [tool.name],
                    "fixable_by": "me",
                    "connect": {
                        "kind": "binding",
                        "provider_key": config["provider_key"],
                        "profile_id": config.get("profile_id"),
                    },
                }
        item = _guarded(tool, config) if config is not None else None
        if item is not None and config is not None:
            guarded[tool.name], matched[tool.name] = item, config
    plan: RuntimeAccessPlan | None = cfg.access_plan
    return ConnectionGuardPolicy(
        mode=mode,
        denied=_denied_names(plan) if plan is not None else {},
        guarded=guarded,
        checks=_checks(plan, matched) if plan is not None else {},
        actor_user_id=cfg.caller_user_id or cfg.agent_owner_user_id or cfg.user_id,
        notify_connection_owners=cfg.room_execution is None,
        resources=resources,
        missing_profiles=missing_profiles,
    )


__all__ = [
    "ConnectionGuardPolicy",
    "CredentialState",
    "GuardMode",
    "GuardedTool",
    "build_connection_guard_policy",
    "read_credential_states",
]
