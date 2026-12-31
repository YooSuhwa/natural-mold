"""The tool information block a root run attaches after its saved instructions (4-1, 4-2).

``build_tool_manifest_prompt`` lists the run's own tools under the names the model calls
them by: its built-in and registry tools and its MCP tools. A tool whose connection is missing
(a connection substitute, 3-4) has the same line as when it is connected, so connecting a
service in the middle of a chat leaves the system prompt as it was. Platform tools (memory,
asking the user, the time helpers every run gets, ...) and skills (they have their own list)
are not listed. A built-in tool's purpose is the first sentence of Moldy's own description; an
MCP tool's is only its server's display name, so nothing an external server wrote reaches the
system prompt (4-A3). The saved instructions are never changed (4-A1).

The block is pinned on the run (``TOOL_MANIFEST_KEY``, D9): with the flag on, a run's first
preparation that is not a resume builds and stores it (``""`` without tools), a resume run
starts with its parent's value (``inherited_manifest``), and every later preparation of
the run attaches the stored value without building it again, so recovery's comparison
of the prepared system prompt holds across generations whatever the connections did in
between (4-A2), and after the flag is turned off (4-A7). A run without the key (one
started with the flag off) attaches nothing.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from langchain_core.tools import BaseTool

from app.agent_runtime.tool_manifest_text import HEADING, INTRO
from app.config import settings

if TYPE_CHECKING:
    from app.guardrails.tool_risk import ToolRiskPolicy

logger = logging.getLogger(__name__)

TOOL_MANIFEST_KEY: Final = "tool_manifest_prompt"
MAX_PURPOSE: Final = 80
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s")


def _flat(text: str) -> str:
    return " ".join(str(text).split())


def _first_sentence(text: str) -> str:
    """The first sentence of ``text`` on one line, at most ``MAX_PURPOSE`` characters."""
    sentence = _SENTENCE_END.split(_flat(text), maxsplit=1)[0]
    if len(sentence) <= MAX_PURPOSE:
        return sentence
    return sentence[: MAX_PURPOSE - 1].rstrip() + "…"


def _own_purposes(tool_configs: Iterable[Mapping[str, Any]]) -> dict[str, str | None]:
    """Run-time name of each built-in or registry tool config -> its registry definition's
    description (``None`` for a built-in tool: the tool object carries Moldy's own)."""
    from app.agent_runtime.prepared_run_tool_inputs import E2E_BUILTIN_KEYS, TEMPORAL_BUILTIN_KEYS
    from app.approvals.tool_grants import runtime_name
    from app.tools.registry import registry

    helpers = {*TEMPORAL_BUILTIN_KEYS, *E2E_BUILTIN_KEYS}
    own: dict[str, str | None] = {}
    for config in tool_configs:
        key = str(config.get("definition_key") or "")
        if config.get("mcp_server_url") or key == "mcp" or not key or key in helpers:
            continue
        definition = None if key.startswith("builtin:") else registry.get(key)
        if definition is None and not key.startswith("builtin:"):
            continue
        description = (
            None if definition is None else (definition.description or definition.display_name)
        )
        own.setdefault(runtime_name(dict(config)), description)
    return own


def _server_names(tool_configs: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    return {
        f"mcp_server:{config['mcp_server_id']}": _flat(str(config.get("mcp_server_name") or ""))
        for config in tool_configs
        if config.get("mcp_server_url") and config.get("mcp_server_id")
    }


def _listed_tools(
    tools: Iterable[BaseTool], *, tool_risk: ToolRiskPolicy | None, model: Any
) -> tuple[list[BaseTool], bool]:
    """The tools the model may call itself, and whether it finds the rest with
    ``tool_search``."""
    from app.guardrails.tool_risk import blocked_names
    from app.tool_gateway.catalog import selected_catalog

    tools = list(tools)
    blocked = frozenset() if tool_risk is None else blocked_names(tool_risk, tools)
    allowed = [tool for tool in tools if tool.name not in blocked]
    catalog = selected_catalog(model, allowed)
    hidden = catalog.unpinned if catalog else ()
    return [tool for tool in allowed if tool.name not in hidden], catalog is not None


def _service_of(tool: BaseTool, servers: dict[str, str]) -> str | None:
    """The display name of the MCP server ``tool`` comes from, connected or not."""
    from app.agent_runtime.mcp_tool_loader import connection_requirement
    from app.tools.keys import ref_of

    resource = (connection_requirement(tool) or {}).get("resource") or {}
    if resource.get("type") == "mcp_server":
        return _flat(str(resource.get("name") or "")) or "MCP"
    ref = ref_of(tool)
    if ref.key.startswith("mcp:") and ref.server in servers:
        return servers[ref.server] or "MCP"
    return None


def build_tool_manifest_prompt(
    tool_configs: Iterable[Mapping[str, Any]],
    tools: Iterable[BaseTool],
    *,
    tool_risk: ToolRiskPolicy | None = None,
    model: Any = None,
) -> str:
    """The 4-1 block for ``tools`` (the run's final tools, names after MCP de-duplication),
    ``""`` when none of them is the run's own. ``tool_configs`` are the run's tool config
    entries (``build_tools_config``): they tell its own built-in and registry tools from the
    platform's and name each MCP tool's server. A tool the company's ``tool_risk`` blocks
    is left out: the graph is built without it (``apply_to_agent``)."""
    configs = list(tool_configs)
    own, servers = _own_purposes(configs), _server_names(configs)
    listed, searchable = _listed_tools(tools, tool_risk=tool_risk, model=model)
    lines: dict[str, str] = {}
    for tool in listed:
        if tool.name in lines:
            continue
        if (service := _service_of(tool, servers)) is not None:
            lines[tool.name] = f"- {tool.name}: {service}"
        elif tool.name in own:
            description = own[tool.name]
            purpose = _first_sentence(tool.description if description is None else description)
            lines[tool.name] = f"- {tool.name}: {purpose}" if purpose else f"- {tool.name}"
    if not lines and not searchable:
        return ""
    block = [HEADING, INTRO, *(lines[name] for name in sorted(lines))]
    if searchable:
        block.append(
            "목록에 없는 기능은 tool_search에 영문으로 검색하고, 찾은 뒤 call_tool로 실행합니다."
        )
    return "\n".join(block)


def build_services_prompt(
    tool_configs: Iterable[Mapping[str, Any]],
    tools: Iterable[BaseTool],
    *,
    tool_risk: ToolRiskPolicy | None = None,
    model: Any = None,
) -> str:
    """``build_tool_manifest_prompt`` for the shared instructions: only what the tool
    definitions do not say, the service behind each MCP tool."""
    from app.agent_runtime.runtime.instructions import services_section

    servers = _server_names(tool_configs)
    listed, searchable = _listed_tools(tools, tool_risk=tool_risk, model=model)
    services: dict[str, str] = {}
    for tool in listed:
        if (service := _service_of(tool, servers)) is not None:
            services.setdefault(tool.name, service)
    return services_section(services, search=searchable)


def preview_tool_manifest(
    tool_configs: Iterable[Mapping[str, Any]],
    skipped: Iterable[Mapping[str, Any]],
    *,
    tool_risk: ToolRiskPolicy | None = None,
    stored_policy: bool = False,
    projected: list[dict[str, str]] | None = None,
    trigger: bool = False,
    excluded: list[dict[str, str]] | None = None,
) -> str:
    """The block a root chat run with ``tool_configs`` and the left-out items ``skipped``
    would build (the settings preview, 4-4), without reaching an MCP server or pinning
    anything: its built-in and registry tools as the run creates them, its MCP tools and
    the connection substitutes ``skipped`` offers under the names the run gives them
    (``planned_mcp_tools``), without the tools a ``stored_policy`` run drops
    (``STORED_RESERVED_TOOL_NAMES``), and a substitute whose name another of these tools,
    the time helpers or ``ask_user`` (every chat run has them) has left out as the run
    leaves it out."""
    from app.agent_runtime.mcp_tool_loader import (
        built_substitutes,
        builtin_substitute_configs,
        connection_requirement,
        free_substitutes,
        planned_mcp_tools,
        substitute_configs,
    )
    from app.agent_runtime.prepared_run_tool_inputs import TEMPORAL_BUILTIN_KEYS
    from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES
    from app.agent_runtime.runtime_preparation_support import append_builtin_tools_impl
    from app.agent_runtime.tool_factory import create_builtin_tool, create_tool_for_runtime
    from app.agent_runtime.tools.ask_user import ask_user

    configs = [dict(config) for config in tool_configs]
    tools: list[BaseTool] = []
    origins: dict[int, str] = {}
    mcp_configs: list[dict[str, Any]] = []
    for config in configs:
        if config.get("mcp_server_url"):
            mcp_configs.append(config)
        elif (tool := create_tool_for_runtime(config)) is not None:
            tools.append(tool)
            origins[id(tool)] = (
                "builtin"
                if str(config.get("definition_key")).startswith("builtin:")
                else "registered"
            )
    left_out = [dict(item) for item in skipped]
    mcp_configs.extend(substitute_configs(left_out, company=tool_risk))
    own_substitutes = builtin_substitute_configs(left_out, company=tool_risk)
    held = built_substitutes(own_substitutes, create_tool_for_runtime)
    origins.update({id(tool): "registered" for tool in held})
    for tool in planned_mcp_tools(mcp_configs):
        origins[id(tool)] = "mcp"
        (held if connection_requirement(tool) is not None else tools).append(tool)
    append_builtin_tools_impl(
        tools, keys=TEMPORAL_BUILTIN_KEYS, create_builtin_tool=create_builtin_tool
    )
    if stored_policy:
        tools = [tool for tool in tools if tool.name not in STORED_RESERVED_TOOL_NAMES]
    if not trigger:
        tools.append(ask_user)
        tools.extend(free_substitutes(held, tools))
    if projected is not None:
        from app.guardrails.tool_risk import blocked_names

        blocked = blocked_names(tool_risk, tools) if tool_risk else set()
        seen: set[str] = set()
        for tool in tools:
            if tool.name in seen:
                continue
            seen.add(tool.name)
            if tool.name in blocked:
                if excluded is not None:
                    excluded.append({"reason": "policy"})
                continue
            origin = origins.get(id(tool), "platform")
            projected.append(
                {
                    "key": f"builtin:{tool.name}"
                    if origin in {"platform", "builtin"}
                    else tool.name,
                    "name": tool.name,
                    "origin": origin,
                    "exposure": "connect" if connection_requirement(tool) is not None else "direct",
                }
            )
    return build_tool_manifest_prompt([*configs, *own_substitutes], tools, tool_risk=tool_risk)


def stored_manifest(metadata: Mapping[str, Any] | None) -> str | None:
    """The block pinned in a run's ``metadata_json`` (``None``: the run has none)."""
    value = (metadata or {}).get(TOOL_MANIFEST_KEY)
    return value if isinstance(value, str) else None


def inherited_manifest(parent_metadata: Mapping[str, Any] | None) -> dict[str, str]:
    """What a resume run's metadata takes from its parent's: the pinned block, if any."""
    value = stored_manifest(parent_metadata)
    return {} if value is None else {TOOL_MANIFEST_KEY: value}


def pins_new_manifest(source: str | None, metadata: Mapping[str, Any] | None) -> bool:
    """This first preparation builds and pins the block: the flag is on, the run is not a
    resume (it starts with its parent's) and has none yet."""
    return (
        bool(settings.tool_manifest_prompt_enabled)
        and source != "resume"
        and stored_manifest(metadata) is None
    )


def with_manifest(metadata: Mapping[str, Any] | None, block: str) -> dict[str, Any]:
    """``metadata`` with ``block`` pinned; every other key kept."""
    return {**(metadata or {}), TOOL_MANIFEST_KEY: block}


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


async def pinned_tool_manifest(cfg: Any, run_id: str | None, build: Callable[[], str]) -> str:
    """The block the root run ``run_id`` (``cfg.conversation_run_id`` when set, or the fenced
    run) attaches, ``""`` for none.

    The stored value when the run has one; else, at the run's first preparation (fence
    generation 1, or a run no worker claimed) of a run ``pins_new_manifest`` allows,
    ``build()``, pinned on the run under its row lock (the metadata is read again there
    and only ``TOOL_MANIFEST_KEY`` changes). A recovery generation never builds one. A
    run with no row (an invoke without a conversation run) attaches ``build()`` with the
    flag on, unpinned; a pin that cannot be read or written attaches nothing, as a
    later generation would find it.
    """

    from sqlalchemy import select

    from app.chat_recovery.fence import current_run_fence, lock_run_fence, open_run_session
    from app.database import async_session, tenant_session
    from app.models.conversation_run import ConversationRun

    async def pin(db: Any, run: ConversationRun, *, first: bool) -> str:
        stored = stored_manifest(run.metadata_json)
        if stored is not None:
            return stored
        if not first or not pins_new_manifest(run.source, run.metadata_json):
            return ""
        block = build()
        run.metadata_json = with_manifest(run.metadata_json, block)
        await db.commit()
        return block

    fence = current_run_fence()
    if fence is not None:
        async with open_run_session(fence) as db:
            return await pin(db, await lock_run_fence(db, fence), first=fence.generation == 1)
    run_uuid = _uuid(getattr(cfg, "conversation_run_id", None)) or _uuid(run_id)
    conversation_id = _uuid(getattr(cfg, "thread_id", None))
    if run_uuid is None or conversation_id is None:
        return build() if settings.tool_manifest_prompt_enabled else ""
    try:
        async with tenant_session(cfg.org_context, maker=async_session) as db:
            run = await db.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == run_uuid,
                    ConversationRun.conversation_id == conversation_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if run is None:
                return build() if settings.tool_manifest_prompt_enabled else ""
            return await pin(db, run, first=True)
    except Exception:
        logger.warning("tool manifest pin unavailable run_id=%s", run_id, exc_info=True)
        return ""


def lease_tool_configs(
    mcp_configs: Sequence[Mapping[str, Any]], origins: Iterable[Any]
) -> list[dict[str, Any]]:
    """The tool configs ``build_tool_manifest_prompt`` reads for a prepared lease: its MCP
    configs and, for each tool it built from a built-in or registry config, that config's
    definition key under the tool's name (``ToolOrigin``)."""
    return [
        *(dict(config) for config in mcp_configs),
        *(
            {"definition_key": origin.key, "name": origin.name}
            for origin in origins
            if origin.source in ("builtin", "registry")
        ),
    ]


__all__ = [
    "HEADING",
    "INTRO",
    "MAX_PURPOSE",
    "TOOL_MANIFEST_KEY",
    "build_services_prompt",
    "build_tool_manifest_prompt",
    "inherited_manifest",
    "lease_tool_configs",
    "pinned_tool_manifest",
    "pins_new_manifest",
    "preview_tool_manifest",
    "stored_manifest",
    "with_manifest",
]
