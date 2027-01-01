"""Selected tools plus trusted origins for prepared-run inputs (parent Task 10).

Converts the legacy ``tools_config`` list (``build_tools_config``) into lease
inputs before the marker: registry/builtin tools are built once with their
already-resolved credentials and declared with a ``ToolOrigin``; MCP entries
are handed to the I13 strict discovery (root only); credential/MCP server IDs
become non-secret digest references. Temporal builtins (and the E2E scripted
helpers when that gate is on) are appended exactly as the legacy preparation
does. ``ask_user`` is an app tool that only interrupts run-local graph state.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import BaseTool

from app.agent_runtime.moldy_platform import Reader
from app.agent_runtime.prepared_run_input_policy import unsupported
from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES
from app.agent_runtime.tool_access_policy import ToolOrigin
from app.agent_runtime.tool_factory import create_builtin_tool
from app.config import settings
from app.conversation_reference.queries import ReferenceScope
from app.guardrails.tool_risk import ToolRiskPolicy, blocked_names

TEMPORAL_BUILTIN_KEYS = (
    "builtin:current_datetime",
    "builtin:resolve_relative_date",
    "builtin:calculator",
)
E2E_BUILTIN_KEYS = ("builtin:e2e_scripted_search", "builtin:e2e_ui_data_demo")
ASK_USER_ORIGIN_KEY = "ask_user"


@dataclass(frozen=True, slots=True)
class PreparedToolSet:
    tools: tuple[BaseTool, ...]
    origins: tuple[ToolOrigin, ...]
    mcp_configs: tuple[dict[str, Any], ...]
    secret_reference_ids: tuple[str, ...]

    @property
    def names(self) -> frozenset[str]:
        return frozenset(tool.name for tool in self.tools)


def builtin_keys() -> tuple[str, ...]:
    extra = E2E_BUILTIN_KEYS if settings.e2e_scripted_model_enabled else ()
    return (*TEMPORAL_BUILTIN_KEYS, *extra)


def _references(config: Mapping[str, Any]) -> list[str]:
    refs = []
    if config.get("definition_key") == "provider" and config.get("profile_id"):
        refs.append(f"profile:{config['profile_id']}")
    if config.get("credential_id"):
        refs.append(f"credential:{config['credential_id']}")
    if config.get("mcp_server_id"):
        refs.append(f"mcp_server:{config['mcp_server_id']}")
    return refs


def append_main_tools(
    tools: list[BaseTool],
    main_read: Reader,
    main_tools: bool,
    company_policy: ToolRiskPolicy | None,
    *,
    main_proposals: bool = False,
    main_draft: bool = False,
    usable: bool = True,
    reason: str | None = None,
) -> list[ToolOrigin]:
    """Use the same reviewed tools for prepared and document-capable main runs. A run that they
    are not ``usable`` for is only told of them, and of the ``reason`` when it calls one."""
    from app.agent_runtime import moldy_platform
    from app.agent_runtime.moldy_refused_calls import shown_only

    origins: list[ToolOrigin] = []
    if main_tools:
        for key in ("builtin:web_search", "builtin:web_scraper"):
            public_tool = create_builtin_tool(key, cited=True)
            if public_tool is None or public_tool.name in {t.name for t in tools}:
                continue
            if company_policy and public_tool.name in blocked_names(company_policy, [public_tool]):
                continue
            tools.append(public_tool if usable else shown_only(public_tool, reason))
            origins.append(ToolOrigin(public_tool.name, "builtin", key))
    private_tools: list[BaseTool] = [moldy_platform.tool(main_read)]
    if main_tools:
        private_tools.append(moldy_platform.visual_tool(main_read))
        if main_proposals:
            private_tools.append(moldy_platform.proposal_tool(main_read))
        if main_draft:
            from app.agent_runtime import moldy_draft_tool

            private_tools.append(moldy_draft_tool.tool())
    for private in private_tools:
        if private.name in {t.name for t in tools}:
            raise unsupported("moldy_main")
        if company_policy and private.name in blocked_names(company_policy, [private]):
            continue
        tools.append(private if usable else shown_only(private, reason))
        origins.append(
            ToolOrigin(
                private.name,
                "app",
                private.name,
                access_class="live_application_resource",
                resource_arg="__moldy_main",
            )
        )
    return origins


def prepared_tool_set(
    tool_configs: Iterable[Mapping[str, Any]],
    *,
    create_tool: Callable[[dict[str, Any]], BaseTool | None],
    allow_mcp: bool,
    stored_policy: bool,
    ask_user_tool: BaseTool | None = None,
    peer_tool: BaseTool | None = None,
    subject: str = "",
    team: bool = False,
    split: bool = False,
    background_member: bool = False,
    references: ReferenceScope | None = None,
    main_read: Reader | None = None,
    main_tools: bool = False,
    main_proposals: bool = False,
    main_draft: bool = False,
    main_usable: bool = True,
    main_reason: str | None = None,
    company_policy: ToolRiskPolicy | None = None,
    memory_tools: Sequence[BaseTool] = (),
    schedule_stop_tool: BaseTool | None = None,
) -> PreparedToolSet:
    """Build the selected tool set once, before the marker, with closed origins."""

    tools: list[BaseTool] = []
    origins: list[ToolOrigin] = []
    mcp: list[dict[str, Any]] = []
    refs: list[str] = []
    for config in tool_configs:
        refs.extend(_references(config))
        if config.get("mcp_server_url"):
            if not allow_mcp:
                raise unsupported(f"{subject}child_mcp")
            mcp.append(dict(config))
            continue
        tool = create_tool(dict(config))
        if tool is None:
            continue
        key = str(config.get("definition_key") or "")
        if key == "provider":
            key = str(config["resource_key"])
        source = "builtin" if key.startswith("builtin:") else "registry"
        tools.append(tool)
        origins.append(ToolOrigin(tool.name, source, key))
    for key in builtin_keys():
        tool = create_builtin_tool(key)
        if tool is not None and tool.name not in {item.name for item in tools}:
            tools.append(tool)
            origins.append(ToolOrigin(tool.name, "builtin", key))
    if stored_policy:
        kept = [i for i, tool in enumerate(tools) if tool.name not in STORED_RESERVED_TOOL_NAMES]
        tools, origins = [tools[i] for i in kept], [origins[i] for i in kept]
    if team:
        from app.team.tools import tools as team_tools

        for item in team_tools(
            child=bool(subject) or background_member, independent=background_member, split=split
        ):
            if item.name in {t.name for t in tools}:
                raise unsupported("team_tool_conflict")
            tools.append(item)
            origins.append(
                ToolOrigin(
                    item.name,
                    "app",
                    item.name,
                    access_class="live_application_resource",
                    resource_arg="__team_conversation",
                )
            )
    for tool in memory_tools:
        if not split or subject or background_member or tool.name in {t.name for t in tools}:
            raise unsupported("memory_tools")
        tools.append(tool)
        origins.append(
            ToolOrigin(
                tool.name,
                "app",
                tool.name,
                access_class="live_application_resource",
                resource_arg="__team_memory",
            )
        )
    if main_read:
        if subject or background_member:
            raise unsupported("moldy_main")
        origins.extend(
            append_main_tools(
                tools,
                main_read,
                main_tools,
                company_policy,
                main_proposals=main_proposals,
                main_draft=main_draft,
                usable=main_usable,
                reason=main_reason,
            )
        )
    if references is not None:
        from app.conversation_reference.tools import build_reference_tools

        if (
            not split
            or subject
            or background_member
            or references.pinned_chats is None
            or references.pinned_files is None
        ):
            raise unsupported("team_reference_scope")
        for ref in build_reference_tools(references):
            if ref.name in {t.name for t in tools}:
                raise unsupported("team_tool_conflict")
            tools.append(ref)
            origins.append(
                ToolOrigin(
                    ref.name,
                    "app",
                    ref.name,
                    access_class="live_application_resource",
                    resource_arg="__team_reference_scope",
                )
            )
    if schedule_stop_tool is not None:
        tools.append(schedule_stop_tool)
        origins.append(
            ToolOrigin(
                schedule_stop_tool.name,
                "app",
                schedule_stop_tool.name,
                access_class="run_output",
            )
        )
    if ask_user_tool is not None:
        tools.append(ask_user_tool)
        origins.append(
            ToolOrigin(ask_user_tool.name, "app", ASK_USER_ORIGIN_KEY, access_class="run_output")
        )
    if peer_tool is not None:
        tools.append(peer_tool)
        origins.append(
            ToolOrigin(
                peer_tool.name,
                "app",
                peer_tool.name,
                access_class="live_application_resource",
                resource_arg="target_id",
            )
        )
    return PreparedToolSet(tuple(tools), tuple(origins), tuple(mcp), tuple(refs))


def merged_origins(sets: Sequence[PreparedToolSet]) -> tuple[ToolOrigin, ...]:
    """One origin per tool name across participants; conflicting origins reject."""

    merged: dict[str, ToolOrigin] = {}
    for tool_set in sets:
        for origin in tool_set.origins:
            seen = merged.setdefault(origin.name, origin)
            if seen != origin:
                raise unsupported(f"tool_origin_conflict:{origin.name}")
    return tuple(merged.values())
