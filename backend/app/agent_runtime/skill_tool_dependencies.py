"""Keep the runtime tool set inside the links the agent was authorized to use."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.approvals.tool_grants import runtime_name
from app.skills.moldy_metadata import SEARCH_DEPENDENCIES, tool_dependencies
from app.tools.registry import registry

SUPPORTED_SKILL_TOOL_DEPENDENCIES = SEARCH_DEPENDENCIES


def build_skill_dependency_tool_configs(
    *,
    agent_skills: Sequence[Mapping[str, Any]],
    existing_tool_configs: Sequence[Mapping[str, Any]],
    user_id: str | None,
    agent_id: str | None,
    org_id: str | None = None,
    tenant_id: str | None = None,
    evaluation: bool = False,
) -> list[dict[str, Any]]:
    """A declaration may describe a tool. It cannot create a new callable or an account."""
    if evaluation:
        return []
    dependencies = {
        dep.key: dep
        for skill in agent_skills
        for dep in tool_dependencies(skill.get("execution_profile") or {})
    }
    authorized = []
    for raw in existing_tool_configs:
        if raw.get("is_skill_dependency") or str(raw.get("tool_id", "")).startswith(
            "skill-dependency:"
        ):
            continue
        config = dict(raw)
        if dependencies:
            key = str(config.get("definition_key") or "")
            mcp = bool(config.get("mcp_server_url"))
            definition = registry.get(key) if key else None
            if mcp or (definition is not None and definition.runner is not None):
                name = runtime_name(dict(config, definition_key="mcp") if mcp else config)
                requested = dependencies.get(name)
                if requested is not None and name in SEARCH_DEPENDENCIES and (mcp or key != name):
                    raise ValueError(f"Skill requires the registered tool named {name!r}")
        authorized.append(config)
    return authorized


__all__ = [
    "SUPPORTED_SKILL_TOOL_DEPENDENCIES",
    "build_skill_dependency_tool_configs",
]
