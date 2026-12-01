from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from langchain_core.tools import BaseTool, StructuredTool

from app.agent_runtime.mcp_app_runtime import mcp_app_context, record_mcp_app_binding
from app.agent_runtime.mcp_auth_context import McpAuthContext
from app.agent_runtime.mcp_auth_errors import McpAuthError, classify_mcp_error
from app.agent_runtime.mcp_destination import split_blocked, transport_credentialed
from app.agent_runtime.mcp_tool_cache import identity_cache_key
from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.mcp import decisions, gateway, sdk
from app.mcp.apps import normalize_tool_ui_meta, tool_allows_visibility
from app.security.key_provider import get_active_key
from app.tools.keys import attach_tool_ref, ref_from_config
from app.tools.risk import attach_tool_risk, mcp_tool_risk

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


# OpenAI's tool-name pattern, which Anthropic's and Gemini's accept too (Gemini also wants a
# leading letter, which ``_qualified_name`` always gives).
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_MAX_TOOL_NAME = 64


@dataclass(frozen=True, slots=True)
class _Origin:
    """The server a loaded tool comes from, as a renamed tool names it (never by its URL)."""

    server_name: str
    identity: str  # the server's id, else its plan key: only ever hashed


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


def _create_mcp_error_stub(name: str) -> BaseTool:
    """MCP 서버 연결 실패 시 에러를 반환하는 stub 도구."""

    async def _call(**kwargs: Any) -> str:
        return f"MCP tool '{name}' is temporarily unavailable. Please try again later."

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
    """List one server's tools and adapt them; each tool call opens its own session."""
    _server, definitions = await sdk.discover(
        server_transport(config), request_timeout=request_timeout
    )
    return [
        sdk.as_langchain_tool(
            definition,
            lambda config=config: server_transport(config),
            inject=inject.get(definition.name),
            request_timeout=request_timeout,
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
    # transport 헤더는 `mcp_transport_headers`(신규 경로, connection
    # 경유) 우선 사용. legacy auth_config["headers"]도 fallback.
    return tc.get("mcp_transport_headers") or _auth_config_to_headers(tc.get("auth_config"))


def _server_key(tc: dict) -> str:
    # 정렬된 JSON 직렬화의 SHA256 단축 해시 — process 재시작 후에도 같은
    # (url, headers) 조합이 같은 key(서버 id 없는 설정은 이름 digest의 재료)를
    # 생성하도록 deterministic 사용. `hash()`는 PYTHONHASHSEED 때문에
    # process-randomized라 HiTL resume 시 tool name이 바뀜 (Codex 8차 adversarial F2).
    # Headers usually carry a token, so a set of them enters keyed, like the URL credentials.
    headers = _transport_headers(tc) or {}
    material = json.dumps(headers, sort_keys=True).encode()
    headers_digest = (
        hmac.digest(get_active_key().raw, b"moldy:mcp-server-headers:v1\0" + material, "sha256")
        if headers
        else hashlib.sha256(material).digest()
    ).hex()[:8]
    return f"{_url_to_server_key(tc['mcp_server_url'])}|{headers_digest}"


def _plan_mcp_servers(mcp_configs: list[dict]) -> _McpPlan:
    plan = _McpPlan()
    # 1. MCP 서버 (URL, transport headers)별로 그룹화 — 같은 URL이어도 다른
    # 연결이 다른 헤더(X-Tenant 등)를 쓸 수 있으므로 URL만으로 묶으면 멀티
    # 테넌트 MCP gateway에서 cross-tenant 헤더 혼선이 발생한다 (Codex 7차
    # adversarial P2). 헤더 조합도 함께 키로 사용해 분리.
    for tc in mcp_configs:
        url = tc["mcp_server_url"]
        tool_name = tc.get("mcp_tool_name", tc["name"])
        headers = _transport_headers(tc)
        key = _server_key(tc)

        if key not in plan.servers:
            plan.servers[key] = {
                "transport": "streamable_http",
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

    # auth 파라미터 키 수집 (스키마에서 숨길 대상)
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
        tool.args_schema = json.loads(json.dumps(schema))  # a copy: auth keys are hidden next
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
    timeout: float,
    *,
    auth_keys: set[str] | None = None,
    max_retries: int = 2,
) -> BaseTool | None:
    """Hide auth params, attach risk/UI metadata and the retry wrapper (``None`` = hidden)."""
    from app.agent_runtime.mcp_cache import MCPToolWithRetry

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
    app_context = mcp_app_context(tool_config, tool_ui_meta)
    risk = mcp_tool_risk(
        t.name,
        metadata=metadata if isinstance(metadata, dict) else None,
        config=risk_config,
    )
    wrapped = MCPToolWithRetry(
        t,
        max_retries=max_retries,
        retry_delay=0.25,
        timeout_seconds=timeout,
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
    # 3. 중복 이름 disambiguation — 겹치는 이름만 서버 prefix (`_qualified_name`).
    # 겹치지 않는 이름은 승인·사용량에 보이던 그대로 둔다; ref는 원래 이름을 유지.
    name_counts: dict[str, int] = {}
    for tool, _ in collected:
        name_counts[tool.name] = name_counts.get(tool.name, 0) + 1

    if any(c > 1 for c in name_counts.values()):
        for tool, origin in collected:
            if name_counts.get(tool.name, 0) > 1:
                tool.name = _qualified_name(origin, tool.name)

    return [tool for tool, _ in collected]


async def _build_mcp_tools(mcp_configs: list[dict]) -> list[BaseTool]:
    """MCP 도구를 서버별로 불러와 감싼다 (app.mcp.sdk)."""
    assert_pre_marker("_build_mcp_tools")
    if not mcp_configs:
        return []

    mcp_configs, blocked = split_blocked(mcp_configs)  # 11.9 credential destinations
    plan = _plan_mcp_servers(mcp_configs)

    # 2. 서버별로 도구 로딩 + 필터링 — (tool, origin) 쌍으로 추적
    collected: list[tuple[BaseTool, _Origin]] = [
        (stub, _origin(blocked_config, _server_key(blocked_config)))
        for blocked_config, stub in blocked
    ]

    from app.agent_runtime.mcp_cache import get_cached_mcp_tools
    from app.config import settings as _settings

    timeout = float(_settings.mcp_connection_timeout)
    for key, config in plan.servers.items():
        server_configs = [tc for (k, _), tc in plan.tool_configs.items() if k == key]
        label = _server_label(server_configs[0])  # logs: never the key or the URL's userinfo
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
            # Appended once the whole server is done: a failure midway falls to the stubs
            # below without leaving a live tool beside a stub of the same name.
            server_collected: list[tuple[BaseTool, _Origin]] = []
            for t in server_tools:
                if t.name in needed:
                    wrapped = _wrap_selected_tool(
                        t, key, config, plan, float(_settings.mcp_connection_timeout)
                    )
                    if wrapped is not None:
                        server_collected.append(
                            (wrapped, _origin(plan.tool_configs[(key, t.name)], key))
                        )
            # Missing from what the server lists, not from what was wrapped: a tool hidden
            # on purpose (MCP Apps visibility) stays hidden.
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
                    _create_mcp_error_stub(tool_name)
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

    return _disambiguate(collected)
