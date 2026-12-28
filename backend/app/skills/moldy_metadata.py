from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from importlib import import_module
from typing import Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.chat_gateway_origin import HttpOrigin
from app.schemas.skill_builder import SkillDraftFile

ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")


SEARCH_DEPENDENCIES = frozenset({"tavily_search", "research_search"})


class McpDependency(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: HttpOrigin
    tool: str = Field(min_length=1, max_length=200, pattern=r"^\S+$")


class ToolDependency(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(pattern=r"^[a-z][a-z0-9._-]{0,79}$")
    definition_key: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.:-]{1,120}$")
    mcp: McpDependency | None = None
    required: bool = Field(default=True, strict=True)
    reason: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def unique_target(self) -> Self:
        if (self.definition_key is None) == (self.mcp is None) or self.key == "root":
            raise ValueError("Each skill dependency must name exactly one tool")
        return self


def tool_dependencies(profile: Mapping[str, Any]) -> tuple[ToolDependency, ...]:
    entries = profile.get("tool_dependencies", [])
    if not isinstance(entries, list) or len(entries) > 100:
        raise ValueError("Invalid skill tool dependency list")
    found: dict[str, ToolDependency] = {}
    for item in entries:
        if isinstance(item, str):
            if item not in SEARCH_DEPENDENCIES:
                raise ValueError(f"Unsupported skill tool dependency: {item}")
            dependency = ToolDependency(key=item, definition_key=item)
        else:
            dependency = ToolDependency.model_validate(item)
        if dependency.key in found:
            raise ValueError("Duplicate skill tool dependency")
        found[dependency.key] = dependency
    return tuple(found.values())


def allowed_tool_names(content: str) -> list[str]:
    """Read SKILL.md's optional suggestion for the inspection report only."""
    from app.skills.inspector import parse_skill_md

    raw = parse_skill_md(content)["metadata"].get("allowed-tools")
    entries = raw.split() if isinstance(raw, str) else raw if isinstance(raw, list) else []
    return list(
        dict.fromkeys(
            item.strip()
            for item in entries[:100]
            if isinstance(item, str) and 0 < len(item.strip()) <= 150
        )
    )


def load_moldy_metadata(
    by_path: Mapping[str, SkillDraftFile],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    moldy_file = by_path.get("agents/moldy.yaml")
    if moldy_file is None:
        return {}, []
    return parse_moldy_metadata_content(moldy_file.content)


class _DeclarationLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("Aliases are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        keys = set()
        for key, _ in node.value:
            if key.tag != "tag:yaml.org,2002:str" or key.value in keys:
                raise yaml.YAMLError("Expected unique string keys")
            keys.add(key.value)
        return super().construct_mapping(node, deep=deep)


def parse_moldy_metadata_content(content: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        loader = _DeclarationLoader(content)
        try:
            loaded = loader.get_single_data()
        finally:
            loader.dispose()
        if isinstance(loaded, dict) and "tool_dependencies" in loaded:
            tools = loaded.pop("tool_dependencies")
            profile = loaded.setdefault("execution_profile", {})
            if (
                not isinstance(profile, dict)
                or profile.setdefault("tool_dependencies", tools) != tools
            ):
                raise yaml.YAMLError("Conflicting tool declarations")
    except (yaml.YAMLError, RecursionError, ValueError, OverflowError) as exc:
        return {}, [
            _issue(
                "MOLDY_METADATA_INVALID",
                "error",
                f"agents/moldy.yaml is invalid YAML: {exc}.",
                "agents/moldy.yaml",
            )
        ]
    if not isinstance(loaded, dict):
        return {}, [
            _issue(
                "MOLDY_METADATA_INVALID",
                "error",
                "agents/moldy.yaml must contain an object.",
                "agents/moldy.yaml",
            )
        ]
    return loaded, []


def execution_profile_from_metadata(metadata: Mapping[str, Any]) -> Mapping[str, Any]:
    value = metadata.get("execution_profile")
    if isinstance(value, Mapping):
        return value
    return {}


def credential_requirements_from_metadata(
    metadata: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    value = metadata.get("credential_requirements")
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def validate_credential_requirements(
    requirements: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if not requirements:
        return []
    import_module("app.credentials.definitions")
    from app.credentials.registry import registry

    issues: list[dict[str, Any]] = []
    for index, requirement in enumerate(requirements):
        path = f"credential_requirements[{index}]"
        missing = [
            field
            for field in ("key", "definition_key", "required", "label")
            if field not in requirement
        ]
        if missing:
            issues.append(
                _issue(
                    "CREDENTIAL_REQUIREMENT_MALFORMED",
                    "error",
                    f"Credential requirement is missing: {', '.join(missing)}.",
                    path,
                )
            )
            continue
        definition_key = str(requirement["definition_key"])
        definition = registry.get(definition_key)
        if definition is None:
            issues.append(
                _issue(
                    "UNKNOWN_CREDENTIAL_DEFINITION",
                    "error",
                    f"Unknown credential definition_key: {definition_key}.",
                    path,
                )
            )
            continue
        definition_fields = {field.name for field in definition.properties}
        declared_fields = _string_set(requirement.get("fields"))
        unknown_fields = declared_fields - definition_fields
        if unknown_fields:
            issues.append(
                _issue(
                    "UNKNOWN_CREDENTIAL_FIELD",
                    "error",
                    f"Unknown credential fields: {', '.join(sorted(unknown_fields))}.",
                    path,
                )
            )
        env_map = requirement.get("env_map")
        if env_map is not None:
            issues.extend(_validate_env_map(env_map, declared_fields, path))
    return issues


def _validate_env_map(
    env_map: object,
    declared_fields: set[str],
    path: str,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    if not isinstance(env_map, Mapping):
        return [_issue("CREDENTIAL_ENV_MAP_INVALID", "error", "env_map must be an object.", path)]
    for raw_field, raw_env_var in env_map.items():
        field = str(raw_field)
        env_var = str(raw_env_var)
        if field not in declared_fields and env_var in declared_fields and ENV_VAR_RE.match(field):
            issues.append(
                _issue(
                    "CREDENTIAL_ENV_MAP_REVERSED",
                    "error",
                    "env_map must be {credential_field_name: ENV_VAR_NAME}.",
                    f"{path}.env_map",
                )
            )
            continue
        if field not in declared_fields:
            issues.append(
                _issue(
                    "CREDENTIAL_ENV_FIELD_UNDECLARED",
                    "error",
                    f"env_map field is not listed in fields: {field}.",
                    f"{path}.env_map",
                )
            )
            continue
        if not ENV_VAR_RE.match(env_var):
            issues.append(
                _issue(
                    "CREDENTIAL_ENV_VAR_INVALID",
                    "error",
                    f"Invalid environment variable name: {env_var}.",
                    f"{path}.env_map",
                )
            )
    return issues


def _string_set(value: object) -> set[str]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return set()
    return {str(item) for item in value}


def _issue(
    code: str,
    severity: str,
    message: str,
    path: str | None = None,
) -> dict[str, Any]:
    return {"code": code, "severity": severity, "path": path, "message": message}
