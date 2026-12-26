from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import PrivateAttr

from app.agent_runtime.mcp_app_runtime import mcp_app_context, record_mcp_app_binding
from app.agent_runtime.mcp_auth_context import McpAuthContext, substitute_result
from app.agent_runtime.mcp_auth_errors import McpAuthError, classify_mcp_error
from app.agent_runtime.mcp_destination import split_blocked, transport_credentialed
from app.agent_runtime.mcp_tool_cache import identity_cache_key
from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.mcp import decisions, gateway, sdk
from app.mcp.apps import normalize_tool_ui_meta, tool_allows_visibility
from app.security.key_provider import get_active_key
from app.tools.keys import attach_tool_ref, ref_from_config
from app.tools.risk import ToolRiskLevel, attach_tool_risk, mcp_tool_risk

if TYPE_CHECKING:
    from app.guardrails.tool_risk import ToolRiskPolicy

logger = logging.getLogger(__name__)


def _auth_config_to_headers(auth_config: dict[str, str] | None) -> dict[str, str]:
    """auth_config를 HTTP 헤더로 변환."""
    if not auth_config:
        return {}
    if "headers" in auth_config:
        return auth_config["headers"]  # type: ignore[return-value]  # legacy: dict 형태 전달 시
    return {}


def _url_to_server_key(url: str) -> str:
    """MCP 서버 URL을 고유 키로 변환: ``<scheme>://[<digest>@]<host><path>``.

    Every part that tells two endpoints apart stays (scheme, host and port, path; a trailing
    ``/`` aside): URLs that share a key share a connection, which calls the second server's
    tools at the first one's URL with the first one's credentials. The parts that can carry
    credentials, userinfo (``user:password@``), path parameters (``;key=…``, from the first
    ``;`` on) and the query, enter as a digest only: two URLs that differ only there stay two
    connections and two cache entries, and no key carries the credentials themselves. The
    digest is keyed with the active master key: without a server id, lease ids (``srv_<id>``,
    in tool names and failure reasons) and renamed tool names come from this key, so a plain
    hash would let anyone who sees one and knows the host and path test guesses of a short
    token offline. Not a per-process key: a HiTL resume rebuilds those names, maybe in
    another process. Rotating the master key changes them, as rotating the credential does.
    """
    parts = urlsplit(url)
    userinfo, _, host = parts.netloc.rpartition("@")
    path, semicolon, params = parts.path.rstrip("/").partition(";")
    if userinfo or semicolon or parts.query:
        secret = json.dumps([userinfo, params, parts.query]).encode()
        digest = hmac.digest(get_active_key().raw, b"moldy:mcp-server-key:v1\0" + secret, "sha256")
        host = f"{digest.hex()[:16]}@{host}"
    return f"{parts.scheme}://{host}{path}"


def _server_label(config: dict[str, Any]) -> str:
    """How logs name a server: its name, else its URL without userinfo, query or fragment."""
    if config.get("mcp_server_name"):
        return str(config["mcp_server_name"])
    parts = urlsplit(str(config.get("mcp_server_url") or ""))
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, "", ""))


_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_MAX_TOOL_NAME = 64


@dataclass(frozen=True, slots=True)
class _Origin:
    """The server a loaded tool comes from, as a renamed tool names it (never by its URL)."""

    server_name: str
    identity: str


def _origin(config: dict[str, Any], key: str) -> _Origin:
    return _Origin(
        str(config.get("mcp_server_name") or ""), str(config.get("mcp_server_id") or key)
    )


def _qualified_name(origin: _Origin, name: str) -> str:
    """The name a tool gets when a tool of another server has the same one.

    ``<server>_<digest>_<tool>``, within ``^[a-zA-Z][a-zA-Z0-9_-]{0,63}$``. ``<server>`` is the
    server's name in ASCII, so the model can tell the two apart (``mcp`` when nothing is
    left); it follows a rename of the server. ``<digest>`` covers the server's id (else its
    plan key) and the tool name: it survives that rename and a credential rotation, and keeps
    tools apart when two servers give the same prefix or a long name is cut. No part comes
    from the URL, which can carry credentials. sha256, not ``hash()``: a HiTL resume rebuilds
    the agent, maybe in another process, and must get the same names.
    """
    digest = hashlib.sha256(f"{origin.identity}\0{name}".encode()).hexdigest()[:8]
    label = _UNSAFE_NAME_CHARS.sub("_", origin.server_name).lower()[:20].strip("_-")
    if not label[:1].isalpha():
        label = f"mcp_{label}" if label else "mcp"
    return f"{label}_{digest}_{_UNSAFE_NAME_CHARS.sub('_', name)}"[:_MAX_TOOL_NAME]


def _hide_auth_params_from_schema(tool: BaseTool, auth_keys: set[str]) -> None:
    """도구의 dict 스키마에서 auth 파라미터를 제거하여 LLM에게 숨김."""
    schema = tool.args_schema
    if not isinstance(schema, dict) or not auth_keys:
        return
    props = schema.get("properties", {})
    required = schema.get("required", [])
    for key in auth_keys:
        props.pop(key, None)
    schema["required"] = [r for r in required if r not in auth_keys]


def _create_mcp_error_stub(name: str, error: Exception) -> BaseTool:
    """MCP 서버 연결 실패 시 에러를 반환하는 stub 도구."""
    from app.agent_runtime.mcp_cache import unreached

    reason = unreached(error) or "the server's tools could not be loaded"

    async def _call(**kwargs: Any) -> str:
        return (
            f"[MCP Tool Error] {name}: {reason}. "
            "This tool is temporarily unavailable. Please try again later."
        )

    tool = StructuredTool.from_function(
        coroutine=_call,
        name=name,
        description=f"MCP tool (currently unavailable): {name}",
    )
    return attach_tool_risk(tool, mcp_tool_risk(name))


def _create_mcp_auth_stub(name: str, error: McpAuthError, config: dict[str, Any]) -> BaseTool:
    """Discovery hit 401/403: calls answer with the typed auth error (F-12)."""
    from app.agent_runtime.mcp_cache import MCPToolWithRetry

    async def _call(**kwargs: Any) -> str:
        raise error

    stub = StructuredTool.from_function(
        coroutine=_call, name=name, description=f"MCP tool (authorization required): {name}"
    )
    wrapped = MCPToolWithRetry(stub, max_retries=1, auth_context=McpAuthContext.from_config(config))
    return attach_tool_risk(wrapped, mcp_tool_risk(name))


def _create_mcp_missing_stub(name: str, config: dict[str, Any]) -> BaseTool:
    """A selected tool the server no longer lists: calls say so instead of the tool vanishing.

    A plain tool (no retry wrapper, auth or decision context), so the connection guard and
    ``mcp.tool_call`` decisions never see it as a live call. It keeps the live tool's ref and
    risk level, so company actions, approvals and ``interrupt_on`` decide as for that tool.
    The text names the server, never its URL (which can carry credentials).
    """
    server_name = config.get("mcp_server_name")
    server = f"MCP server '{server_name}'" if server_name else "this MCP server"
    remedy = (
        "Ask the agent's owner to refresh that server's tool list on the MCP servers "
        "screen, or to remove this tool from the agent."
    )

    async def _call(**kwargs: Any) -> str:
        return f"MCP tool '{name}' was not run: {server} no longer offers it. {remedy}"

    stub = StructuredTool.from_function(
        coroutine=_call,
        name=name,
        description=f"MCP tool '{name}' is no longer offered by {server}. {remedy}",
    )
    approved = config.get("mcp_approved_definition")
    approved = approved if isinstance(approved, dict) else {}
    annotations = approved.get("annotations")
    risk_config = _risk_config(
        config, name, config.get("mcp_server_url"), str(approved.get("description") or "")
    )
    risk = mcp_tool_risk(
        name,
        metadata=dict(annotations) if isinstance(annotations, dict) else None,
        config=risk_config,
    )
    attach_tool_ref(stub, ref_from_config({"definition_key": "mcp", **config}, name=name))
    return attach_tool_risk(stub, risk)


SUBSTITUTE_CONFIG = "mcp_connection_substitute"
"""Key of a connection substitute's entry among the MCP configs: the left-out server's
requirement (internal form) the substitute's call asks for (3-4)."""


class _CallNotSent(Exception):
    """A connection substitute's call failing, as the auth stub's call does (3-4)."""


class ConnectionSubstituteTool(BaseTool):
    """An approved MCP tool of a server the run left out for its connection (3-4).

    Same name and input schema as the tool has when connected; a call reaches no server and
    answers the auth error result of the server's requirement, which the connection guard
    turns into the in-run card. Like the auth stub's, the call fails, so the chat shows a
    failed call rather than the result text. No risk level or ref: nothing is sent, so the
    call asks for no approval before the card (the connected tool's own call does)."""

    _requirement: dict[str, Any] = PrivateAttr(default_factory=dict)

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> ConnectionSubstituteTool:
        approved = config.get("mcp_approved_definition") or {}
        tool = cls(
            name=str(config["mcp_tool_name"]),
            description=str(approved.get("description") or ""),
            args_schema=json.loads(json.dumps(approved["input_schema"])),
        )
        tool._requirement = dict(config[SUBSTITUTE_CONFIG])
        return tool

    @property
    def requirement(self) -> dict[str, Any]:
        return dict(self._requirement)

    def _run(self, *args: Any, **kwargs: Any) -> str:
        return substitute_result(self._requirement, self.name)[0]

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        raise _CallNotSent

    async def ainvoke(self, input: Any, config: RunnableConfig | None = None, **kwargs: Any) -> Any:
        try:
            return await super().ainvoke(input, config=config, **kwargs)
        except _CallNotSent:
            content, artifact = substitute_result(self._requirement, self.name)
        call_id = input.get("id") if isinstance(input, dict) else None
        if not isinstance(call_id, str):
            return content
        return ToolMessage(
            content, artifact=artifact, tool_call_id=call_id, name=self.name, status="error"
        )


def substitute_configs(
    items: list[dict[str, Any]], *, company: ToolRiskPolicy | None = None
) -> list[dict[str, Any]]:
    """The MCP config entries of the connection substitutes ``items`` offer (3-4), less
    those the run's ``company`` policy hides: it judges each by the ref the tool has when
    connected and the risk level the offer kept (an MCP tool's level when the offer kept
    none), as it judges the connected tool, and the substitute itself by its name
    (``hides_stand_in``), as ``apply_to_agent`` will."""
    from app.credentials.connection_requirements import (
        SUBSTITUTE_KEY,
        substitute_tools,
        without_substitute,
    )
    from app.guardrails.tool_risk import hides_stand_in

    configs: list[dict[str, Any]] = []
    for item in items:
        offer = item.get(SUBSTITUTE_KEY) or {}
        [requirement] = without_substitute([item])
        for tool in substitute_tools(item):
            approved = tool.get("mcp_approved_definition")
            schema = approved.get("input_schema") if isinstance(approved, dict) else None
            if not isinstance(schema, dict) or not schema:
                continue
            config = {
                "mcp_server_id": str((item.get("resource") or {}).get("id")),
                "mcp_server_name": str(offer.get("mcp_server_name") or ""),
                "mcp_tool_id": tool.get("mcp_tool_id"),
                "mcp_tool_name": str(tool["mcp_tool_name"]),
                "mcp_approved_definition": approved,
                SUBSTITUTE_CONFIG: requirement,
            }
            if company is not None and hides_stand_in(
                company,
                ref_from_config({"definition_key": "mcp", **config}, name=config["mcp_tool_name"]),
                _offered_level(tool.get("mcp_risk_level")),
            ):
                continue
            configs.append(config)
    return configs


def substitute_taken_names(tools_config: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    """The names no connection substitute is offered under (3-4): those of the run's own
    tools other than MCP ones (``_disambiguate`` keeps MCP names of two servers apart) and
    those Deep Agents and the runtime give their tools (``STORED_RESERVED_TOOL_NAMES``). A
    substitute with one of them would take that tool's place, or a stored runtime policy
    would drop it after the notice left its tool out, so the notice keeps the tool."""
    from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES
    from app.approvals.tool_grants import runtime_name

    own = {
        runtime_name(dict(config)) for config in tools_config if not config.get("mcp_server_url")
    }
    return frozenset(own) | STORED_RESERVED_TOOL_NAMES


def free_substitutes(substitutes: Sequence[BaseTool], tools: Sequence[BaseTool]) -> list[BaseTool]:
    """``substitutes`` whose names neither a tool in ``tools`` (the run's others) nor one
    Deep Agents adds has: a substitute never takes another tool's place (3-4). The offer
    already left out the names ``substitute_taken_names`` knows, so one left out here is a
    name only the runtime's own tools have, and its notice no longer lists the tool."""
    from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES

    taken = {tool.name for tool in tools} | STORED_RESERVED_TOOL_NAMES
    free = [tool for tool in substitutes if tool.name not in taken]
    if len(free) < len(substitutes):
        logger.warning(
            "connection substitutes left out: another tool has the name %s",
            sorted(tool.name for tool in substitutes if tool.name in taken),
        )
    return free


def _offered_level(raw: Any) -> ToolRiskLevel:
    try:
        return ToolRiskLevel(str(raw))
    except ValueError:
        return ToolRiskLevel.EXTERNAL_MUTATION


def server_inject(plan: _McpPlan, key: str) -> dict[str, dict[str, Any]]:
    """Only this server's ``auth_config`` is injected (the cache key covers it)."""
    return {name: dict(auth) for name, auth in plan.server_tool_auth.get(key, {}).items()}


def _uuid_or_none(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def server_transport(config: dict[str, Any]) -> Any:
    """A fresh SDK transport for one planned server (one per session).

    Through the gateway (D10) the connection may call only the tools this run selected.
    """
    identity = config.get("identity") or {}
    return sdk.http_transport(
        str(config.get("transport") or "streamable_http"),
        str(config["url"]),
        config.get("headers") or None,
        credentialed=bool(config.get("credentialed")),
        scope=sdk.GatewayScope(
            tools=tuple(sorted(config.get("tools") or ())),
            actor_id=_uuid_or_none(identity.get("user_id")),
            tenant_id=_uuid_or_none(identity.get("tenant_id")),
            org_id=_uuid_or_none(identity.get("org_id")),
            agent_id=_uuid_or_none(identity.get("agent_id")),
        ),
    )


async def load_server_tools(
    config: dict[str, Any], inject: dict[str, dict[str, Any]], request_timeout: float
) -> list[BaseTool]:
    """List one server's tools and adapt them; each tool call opens its own session.

    The adapted tools have no time limit of their own: they are cached, and the limit of a
    call is its server's (``_wrap_selected_tool``).
    """
    _server, definitions = await sdk.discover(
        server_transport(config), request_timeout=request_timeout
    )
    return [
        sdk.as_langchain_tool(
            definition,
            lambda config=config: server_transport(config),
            inject=inject.get(definition.name),
        )
        for definition in definitions
    ]


@dataclass(slots=True)
class _McpPlan:
    servers: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_filter: dict[str, set[str]] = field(default_factory=dict)
    tool_auth: dict[str, dict] = field(default_factory=dict)
    server_tool_auth: dict[str, dict[str, dict]] = field(default_factory=dict)
    tool_configs: dict[tuple[str, str], dict] = field(default_factory=dict)
    auth_param_keys: set[str] = field(default_factory=set)


def _transport_headers(tc: dict) -> dict[str, str]:
    return tc.get("mcp_transport_headers") or _auth_config_to_headers(tc.get("auth_config"))


def _transport(tc: dict) -> str:
    return "sse" if tc.get("mcp_server_transport") == "sse" else "streamable_http"


def _server_key(tc: dict) -> str:
    """One connection. An SSE one is marked; the other keys stay as saved runs name them."""
    headers = _transport_headers(tc) or {}
    material = json.dumps(headers, sort_keys=True).encode()
    headers_digest = (
        hmac.digest(get_active_key().raw, b"moldy:mcp-server-headers:v1\0" + material, "sha256")
        if headers
        else hashlib.sha256(material).digest()
    ).hex()[:8]
    key = f"{_url_to_server_key(tc['mcp_server_url'])}|{headers_digest}"
    return f"{key}|sse" if _transport(tc) == "sse" else key


def _plan_mcp_servers(mcp_configs: list[dict]) -> _McpPlan:
    plan = _McpPlan()
    for tc in mcp_configs:
        url = tc["mcp_server_url"]
        tool_name = tc.get("mcp_tool_name", tc["name"])
        headers = _transport_headers(tc)
        key = _server_key(tc)

        if key not in plan.servers:
            plan.servers[key] = {
                "transport": _transport(tc),
                "url": url,
                "headers": headers or None,
                "credentialed": transport_credentialed(tc),
                "identity": {
                    field: tc.get(field) for field in ("user_id", "tenant_id", "org_id", "agent_id")
                },
                "tools": [],
            }
            plan.tool_filter[key] = set()

        plan.tool_filter[key].add(tool_name)
        plan.servers[key]["tools"] = sorted(plan.tool_filter[key])
        plan.tool_configs[(key, tool_name)] = tc

        auth = tc.get("auth_config")
        if auth:
            plan.tool_auth[tool_name] = auth
            plan.server_tool_auth.setdefault(key, {})[tool_name] = auth

    for auth in plan.tool_auth.values():
        plan.auth_param_keys.update(auth.keys())
    return plan


def _apply_approved_definition(tool: BaseTool, config: dict[str, Any]) -> None:
    """D11: show the model the reviewed description, schema and annotations.

    A server that changed a tool since its review keeps being described by the approved
    version until a manager reviews the change (``app.mcp.review``); risk levels read the
    approved annotations too.
    """
    approved = config.get("mcp_approved_definition")
    if not isinstance(approved, dict):
        return
    tool.description = str(approved.get("description") or "")
    schema = approved.get("input_schema")
    if isinstance(schema, dict) and schema:
        tool.args_schema = json.loads(json.dumps(schema))
    metadata = dict(getattr(tool, "metadata", None) or {})
    for hint in [k for k in metadata if k.endswith("Hint") or k == "title"]:
        metadata.pop(hint)
    metadata.update(approved.get("annotations") or {})
    tool.metadata = metadata


def _risk_config(
    tool_config: dict[str, Any], name: str, server_url: Any, description: str | None
) -> dict[str, Any]:
    """The config one selected tool's risk level and ref are read from."""
    risk_config = dict(tool_config)
    risk_config.setdefault("definition_key", "mcp")
    risk_config.setdefault("name", name)
    risk_config.setdefault("mcp_tool_name", name)
    risk_config.setdefault("mcp_server_url", server_url)
    if description and not risk_config.get("description"):
        risk_config["description"] = description
    return risk_config


def _wrap_selected_tool(
    t: BaseTool,
    key: str,
    config: dict[str, Any],
    plan: _McpPlan,
    *,
    auth_keys: set[str] | None = None,
    max_retries: int = 2,
) -> BaseTool | None:
    """Hide auth params, attach risk/UI metadata and the retry wrapper (``None`` = hidden)."""
    from app.agent_runtime.mcp_cache import MCPToolWithRetry
    from app.config import settings

    _apply_approved_definition(t, plan.tool_configs.get((key, t.name), {}))
    _hide_auth_params_from_schema(t, plan.auth_param_keys if auth_keys is None else auth_keys)
    risk_config = _risk_config(
        plan.tool_configs.get((key, t.name), {}), t.name, config.get("url"), t.description
    )
    metadata = getattr(t, "metadata", None)
    raw_meta = metadata.get("_meta") if isinstance(metadata, dict) else None
    tool_ui_meta = normalize_tool_ui_meta(raw_meta)
    if tool_ui_meta is not None and not tool_allows_visibility(tool_ui_meta, "model"):
        return None
    tool_config = plan.tool_configs.get((key, t.name))
    call_timeout = (tool_config or {}).get("mcp_call_timeout_seconds")
    app_context = mcp_app_context(tool_config, tool_ui_meta)
    risk = mcp_tool_risk(
        t.name,
        metadata=metadata if isinstance(metadata, dict) else None,
        config=risk_config,
    )
    wrapped = MCPToolWithRetry(
        t,
        max_retries=max_retries if risk.risk_level == ToolRiskLevel.READ_ONLY else 1,
        read_only=risk.risk_level == ToolRiskLevel.READ_ONLY,
        retry_delay=0.25,
        timeout_seconds=float(call_timeout or settings.mcp_call_timeout),
        mcp_app_context=app_context,
        binding_recorder=(record_mcp_app_binding if app_context is not None else None),
        auth_context=McpAuthContext.from_config(tool_config or {}),
        decision_context=decisions.DecisionContext.from_config(
            tool_config or {}, risk_level=str(risk.risk_level.value), gateway=gateway.enabled()
        ),
    )
    attach_tool_ref(wrapped, ref_from_config(risk_config, name=t.name))
    return attach_tool_risk(wrapped, risk)


def _disambiguate(collected: list[tuple[BaseTool, _Origin]]) -> list[BaseTool]:
    name_counts: dict[str, int] = {}
    for tool, _ in collected:
        name_counts[tool.name] = name_counts.get(tool.name, 0) + 1

    if any(c > 1 for c in name_counts.values()):
        for tool, origin in collected:
            if name_counts.get(tool.name, 0) > 1:
                tool.name = _qualified_name(origin, tool.name)

    return [tool for tool, _ in collected]


def planned_mcp_tools(mcp_configs: list[dict]) -> list[BaseTool]:
    """The tools ``_build_mcp_tools`` gives ``mcp_configs`` under the same names, without
    reaching a server (the settings preview of the tool information block, 4-4).

    Each selected tool is the stand-in a run has when its server no longer lists it (its
    ref and risk level), a blocked one the run's stub and a connection substitute itself;
    ``_disambiguate`` renames them as it renames the run's tools. Only a tool its server's
    live listing shows to the app alone, which a run hides, is not known here."""
    substitutes = [config for config in mcp_configs if config.get(SUBSTITUTE_CONFIG)]
    mcp_configs = [config for config in mcp_configs if not config.get(SUBSTITUTE_CONFIG)]
    mcp_configs, blocked = split_blocked(mcp_configs)
    plan = _plan_mcp_servers(mcp_configs)
    collected: list[tuple[BaseTool, _Origin]] = [
        (stub, _origin(blocked_config, _server_key(blocked_config)))
        for blocked_config, stub in blocked
    ]
    for (key, tool_name), tool_config in plan.tool_configs.items():
        collected.append(
            (_create_mcp_missing_stub(tool_name, tool_config), _origin(tool_config, key))
        )
    collected.extend(
        (ConnectionSubstituteTool.from_config(config), _origin(config, ""))
        for config in substitutes
    )
    return _disambiguate(collected)


async def _build_mcp_tools(mcp_configs: list[dict]) -> list[BaseTool]:
    """MCP 도구를 서버별로 불러와 감싼다 (app.mcp.sdk)."""
    assert_pre_marker("_build_mcp_tools")
    if not mcp_configs:
        return []

    substitutes = [config for config in mcp_configs if config.get(SUBSTITUTE_CONFIG)]
    mcp_configs = [config for config in mcp_configs if not config.get(SUBSTITUTE_CONFIG)]
    mcp_configs, blocked = split_blocked(mcp_configs)
    plan = _plan_mcp_servers(mcp_configs)

    collected: list[tuple[BaseTool, _Origin]] = [
        (stub, _origin(blocked_config, _server_key(blocked_config)))
        for blocked_config, stub in blocked
    ]

    from app.agent_runtime.mcp_cache import get_cached_mcp_tools
    from app.config import settings as _settings

    timeout = float(_settings.mcp_connection_timeout)
    for key, config in plan.servers.items():
        server_configs = [tc for (k, _), tc in plan.tool_configs.items() if k == key]
        label = _server_label(server_configs[0])
        identity_key, cache_tags = identity_cache_key(
            key, server_configs, plan.server_tool_auth.get(key, {})
        )
        try:

            async def _load_server_tools(
                *,
                cache_key: str = key,
                server_config: dict[str, Any] = config,
            ) -> list[BaseTool]:
                return await asyncio.wait_for(
                    load_server_tools(server_config, server_inject(plan, cache_key), timeout),
                    timeout=timeout,
                )

            server_tools = await get_cached_mcp_tools(
                identity_key,
                _load_server_tools,
                ttl_seconds=max(1.0, float(_settings.mcp_connection_timeout) * 30),
                tags=cache_tags,
            )
            needed = plan.tool_filter[key]
            server_collected: list[tuple[BaseTool, _Origin]] = []
            for t in server_tools:
                if t.name in needed:
                    wrapped = _wrap_selected_tool(t, key, config, plan)
                    if wrapped is not None:
                        server_collected.append(
                            (wrapped, _origin(plan.tool_configs[(key, t.name)], key))
                        )
            for tool_name in sorted(needed - {t.name for t in server_tools}):
                logger.warning("MCP server %s no longer offers tool %s", label, tool_name)
                tool_config = plan.tool_configs[(key, tool_name)]
                server_collected.append(
                    (_create_mcp_missing_stub(tool_name, tool_config), _origin(tool_config, key))
                )
            collected.extend(server_collected)
        except Exception as exc:
            auth_error = classify_mcp_error(exc)
            if auth_error is None:
                logger.warning("MCP tool loading failed for %s", label, exc_info=True)
            else:
                logger.warning("MCP tool loading for %s refused: %s", label, auth_error.kind)
            for tool_name in plan.tool_filter[key]:
                stub = (
                    _create_mcp_error_stub(tool_name, exc)
                    if auth_error is None
                    else _create_mcp_auth_stub(
                        tool_name, auth_error, plan.tool_configs[(key, tool_name)]
                    )
                )
                attach_tool_ref(
                    stub,
                    ref_from_config(
                        {"definition_key": "mcp", **plan.tool_configs[(key, tool_name)]},
                        name=tool_name,
                    ),
                )
                collected.append((stub, _origin(plan.tool_configs[(key, tool_name)], key)))

    collected.extend(
        (ConnectionSubstituteTool.from_config(config), _origin(config, ""))
        for config in substitutes
    )
    return _disambiguate(collected)
