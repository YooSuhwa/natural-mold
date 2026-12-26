"""Characterize the public Deep Agents runtime facade without compiling a graph."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

import pytest
from deepagents.backends import StateBackend
from deepagents.middleware.filesystem import FilesystemPermission
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.tools import StructuredTool

from app.agent_runtime import executor, runtime_config
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.runtime import models
from app.agent_runtime.runtime_config import AgentConfig
from tests.agent_runtime.runtime_contract_helpers import (
    JSONValue,
    assert_contract_matches,
    load_contract_fixture,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

_FIXTURE_NAME = "runtime_facade_v1.json"
_PATCH_POINTS = (
    "create_deep_agent",
    "build_agent",
    "convert_to_langchain_messages",
    "create_tool_for_runtime",
    "_build_model_candidates",
    "_load_memory_context",
    "_memory_write_policy_for_run",
    "_DATA_DIR",
)


@dataclass(frozen=True, slots=True)
class _NamedMiddleware:
    name: str


def _contract_tool_runner() -> str:
    """Return the deterministic fixture payload for the runtime boundary."""

    return "contract"


_CONTRACT_TOOL = StructuredTool.from_function(
    _contract_tool_runner,
    name="tool-a",
    description="Deterministic contract fixture tool.",
)


def _annotation_name(annotation: object) -> str:
    """Normalize annotations without leaking module-object addresses."""

    if annotation is inspect.Signature.empty:
        return "empty"
    if isinstance(annotation, str):
        return annotation
    module = getattr(annotation, "__module__", None)
    qualname = getattr(annotation, "__qualname__", None)
    if isinstance(module, str) and isinstance(qualname, str):
        return f"{module}.{qualname}"
    return str(annotation)


def _is_positional(parameter: inspect.Parameter) -> bool:
    return parameter.kind is not inspect.Parameter.KEYWORD_ONLY


def _signature_shape(
    target: Callable[..., object], reviewed: Collection[str]
) -> dict[str, JSONValue]:
    """Describe an exported callable without the new options that no existing call notices."""

    signature = inspect.signature(target)
    kept: list[inspect.Parameter] = []
    for parameter in reversed([*signature.parameters.values()]):
        required = parameter.default is inspect.Signature.empty
        moves_others = _is_positional(parameter) and any(map(_is_positional, kept))
        if parameter.name in reviewed or required or moves_others:
            kept.insert(0, parameter)
    parameters: list[JSONValue] = []
    for parameter in kept:
        default = (
            "required"
            if parameter.default is inspect.Signature.empty
            else "none"
            if parameter.default is None
            else f"value:{type(parameter.default).__name__}"
        )
        parameters.append(
            {
                "name": parameter.name,
                "kind": parameter.kind.name.lower(),
                "annotation": _annotation_name(parameter.annotation),
                "default": default,
            }
        )
    return {"parameters": parameters, "return": _annotation_name(signature.return_annotation)}


def _permissions_shape(permissions: list[FilesystemPermission] | None) -> list[JSONValue]:
    """Serialize permission policy fields consumed by the filesystem middleware."""

    return [
        {"operations": list(rule.operations), "paths": list(rule.paths), "mode": rule.mode}
        for rule in permissions or []
    ]


def _subagent_shape(
    spec: dict[str, Any],
    *,
    parent_backend: StateBackend,
    opaque: dict[str, Any],
) -> dict[str, JSONValue]:
    """Project only the stable subagent fields owned by the build boundary."""

    middleware = spec.get("middleware", [])
    return {
        "name": str(spec["name"]),
        "middleware": [str(item.name) for item in middleware],
        "tools": [str(tool.name) for tool in spec.get("tools", [])],
        "permissions": _permissions_shape(spec.get("permissions")),
        "has_skills": "skills" in spec,
        "backend_is_parent": getattr(middleware[0], "backend", None) is parent_backend
        if middleware
        else False,
        "opaque_identity_preserved": spec is opaque,
        "graph_id": spec.get("graph_id") if isinstance(spec.get("graph_id"), str) else None,
    }


async def collect_runtime_facade_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """Observe facade exports plus deterministic parent/child build wiring."""

    exported = sorted(executor.__all__)
    reviewed: Any = load_contract_fixture(_FIXTURE_NAME)["signatures"]
    signatures = {
        name: _signature_shape(
            getattr(executor, name),
            [parameter["name"] for parameter in reviewed.get(name, {}).get("parameters", [])],
        )
        for name in exported
        if callable(getattr(executor, name))
    }
    captured: list[dict[str, Any]] = []

    def capture_deep_agent(**kwargs: Any) -> str:
        captured.append(kwargs)
        return "contract-agent"

    monkeypatch.setattr(builder, "create_deep_agent", capture_deep_agent)
    backend = StateBackend()
    model = FakeListChatModel(responses=["contract"])
    parent_permissions = [
        FilesystemPermission(operations=["read"], paths=["/contract/parent/**"], mode="allow")
    ]
    child_permissions = [
        FilesystemPermission(operations=["write"], paths=["/contract/child/**"], mode="interrupt")
    ]
    input_middleware = [
        _NamedMiddleware("FilesystemMiddleware"),
        _NamedMiddleware("TodoListMiddleware"),
        _NamedMiddleware("retained-first"),
        _NamedMiddleware("retained-second"),
    ]
    opaque = {"name": "remote", "description": "opaque", "graph_id": "contract-remote"}
    declarative = {
        "name": "child",
        "description": "declarative",
        "system_prompt": "contract-child",
        "permissions": child_permissions,
        "middleware": input_middleware,
    }
    builder.build_agent(model, [_CONTRACT_TOOL], "<base>", backend=backend)
    builder.build_agent(
        model,
        [_CONTRACT_TOOL],
        "<base>",
        middleware=input_middleware,
        interrupt_on={"tool-a": {"allowed_decisions": ["approve"]}},
        backend=backend,
        skills=["/contract/skills"],
        permissions=parent_permissions,
        subagents=[declarative, opaque],
    )
    defaults, configured = captured
    configured_subagents = configured["subagents"]

    async def no_mcp_tools(_configs: list[dict[str, Any]]) -> list[Any]:
        return []

    async def memory_policy(*_args: Any, **_kwargs: Any) -> str:
        return "off"

    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
    monkeypatch.setattr(builder, "_build_mcp_tools", no_mcp_tools)
    monkeypatch.setattr(builder, "_append_temporal_tools", lambda tools: None)
    monkeypatch.setattr(builder, "_append_e2e_scripted_search_tool", lambda tools: None)
    monkeypatch.setattr(builder, "_append_e2e_ui_data_demo_tool", lambda tools: None)
    monkeypatch.setattr(builder, "_memory_write_policy_for_run", memory_policy)
    monkeypatch.setattr(
        builder,
        "_build_default_reliability_middleware",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(builder, "get_provider_middleware", lambda _provider: [])
    monkeypatch.setattr(
        builder,
        "_system_prompt_with_temporal_context",
        lambda prompt: f"<temporal>{prompt}</temporal>",
    )
    monkeypatch.setattr(
        builder,
        "_artifact_file_instruction_prompt",
        lambda _thread_id: "<artifact>",
    )
    monkeypatch.setattr(builder, "_interactive_tool_instruction_prompt", lambda: "<interactive>")
    prepared = await builder._prepare_runtime_components(
        AgentConfig(
            "provider",
            "model",
            None,
            None,
            "<base>",
            [],
            "contract-thread",
            org_context=unit_context(TEST_USER_ID),
        ),
        is_trigger_mode=False,
        include_ask_user=True,
        include_agent_memory_file=False,
    )

    return {
        "executor_exports": exported,
        "signatures": signatures,
        "patch_points": {
            "runtime.models": {"build_candidate": hasattr(models, "build_candidate")},
            "runtime_component_builder": {name: hasattr(builder, name) for name in _PATCH_POINTS},
            "runtime_config": {"_DATA_DIR": hasattr(runtime_config, "_DATA_DIR")},
        },
        "build_agent": {
            "keyword_keys": sorted(configured),
            "defaults_none_keyword_keys": sorted(
                key for key, value in defaults.items() if value is None
            ),
            "configured_none_keyword_keys": sorted(
                key for key, value in configured.items() if value is None
            ),
            "middleware_names": [item.name for item in configured["middleware"]],
            "filesystem_tools": [tool.name for tool in configured["middleware"][0].tools],
            "permissions": _permissions_shape(configured["permissions"]),
            "subagents": [
                _subagent_shape(spec, parent_backend=backend, opaque=opaque)
                for spec in configured_subagents
            ],
        },
        "prepared": {
            "prompt_markers": [
                marker
                for marker in ("<temporal>", "<base>", "<artifact>", "<interactive>")
                if marker in prepared.system_prompt
            ],
            "permissions": _permissions_shape(prepared.permissions),
        },
    }


@pytest.mark.asyncio
async def test_runtime_facade_matches_reviewed_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Given the current facade, it retains the reviewed public build contract."""

    manifest = await collect_runtime_facade_contract(monkeypatch)

    assert_contract_matches(_FIXTURE_NAME, manifest)


def test_only_new_options_that_no_existing_call_notices_are_left_out() -> None:
    def reviewed(a: int, b: int = 0, *, c: int = 0) -> None: ...

    def appended(a: int, b: int = 0, new: int = 0, *, extra: int = 0, c: int = 0) -> None: ...

    def inserted(a: int, new: int = 0, b: int = 0, *, c: int = 0) -> None: ...

    def required(a: int, b: int = 0, *, c: int = 0, new: int) -> None: ...

    def renamed(a: int, b: int = 0, *, d: int = 0) -> None: ...

    names = ("a", "b", "c")
    shape = _signature_shape(reviewed, names)
    assert _signature_shape(appended, names) == shape
    for changed in (inserted, required, renamed):
        assert _signature_shape(changed, names) != shape


def test_agent_config_preserves_legacy_positional_model_params_slot() -> None:
    """The additive policy field must not shift the established positional prefix."""
    model_params = {"temperature": 0.25}

    config = AgentConfig(
        "provider",
        "model",
        None,
        None,
        "<base>",
        [],
        "contract-thread",
        model_params,
        org_context=unit_context(TEST_USER_ID),
    )

    assert config.model_params is model_params
    assert config.runtime_policy.source == "legacy_compat"
