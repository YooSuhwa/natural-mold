"""Installed-parity per-child middleware stack for prepared children (I12).

Prepared children are compiled before the materialization marker, so the
stock ``create_deep_agent`` never processes them. This module rebuilds each
child's processed spec exactly as the installed ``deepagents.graph`` does for
declarative subagents and the implicit ``general-purpose`` child: filesystem
middleware with the child's permissions, summarization, tool-call patching,
harness-profile extras, skills, prompt caching, model refusal handling, middleware
exclusion, inherited ``interrupt_on`` merged with permission interrupts, and profile
prompt/tool-description rewrites. The installed helpers are reused (imported,
never edited); only the order of calls is mirrored. ``head``/``tail`` splice
app wrappers around the spec's own middleware so a nested interceptor stays the
first app tool-call wrapper. A ``_moldy_actor_id`` scopes the base stack's
backend the way the app normalizer scopes declarative children.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.profiles.harness.harness_profiles import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
)
from langchain.agents.middleware import AgentMiddleware

from app.agent_runtime.deep_agent_factory import actor_backend_impl
from app.agent_runtime.deepagents_private import (
    _REQUIRED_MIDDLEWARE_CLASSES,
    _REQUIRED_MIDDLEWARE_NAMES,
    _apply_custom_middleware,
    _apply_excluded_middleware,
    _apply_profile_prompt,
    _apply_tool_description_overrides,
    _bind_backend,
    _build_interrupt_on_from_permissions,
    _harness_profile_for_model,
    _merge_fs_interrupt_on,
    _passed_skills_sources,
    _ToolExclusionMiddleware,
    _validate_excluded_middleware_config,
    _verify_excluded_middleware_coverage,
    append_prompt_caching_middleware,
)
from app.agent_runtime.moldy_budget import is_main
from app.agent_runtime.moldy_refused_calls import RefusedCalls
from app.agent_runtime.offload_storage import GENERAL_PURPOSE_ACTOR
from app.agent_runtime.prepared_subagent_catalog import ACTOR_ID_KEY, PreparedChild
from app.agent_runtime.private_chat_summarization import private_chat_summarizer
from app.agent_runtime.runtime.tool_result_boundary import ToolResultBoundary
from app.agent_runtime.runtime.tool_texts import told
from app.agent_runtime.summarization_defaults import create_summarization_middleware

type _Middleware = AgentMiddleware[Any, Any, Any]


def _apply_profile_middleware(
    stack: list[_Middleware],
    profile: HarnessProfile,
    custom: Sequence[_Middleware],
    *,
    core_names: set[str] | None,
    verify: bool,
) -> list[_Middleware]:
    required = {
        "required_classes": _REQUIRED_MIDDLEWARE_CLASSES,
        "required_names": _REQUIRED_MIDDLEWARE_NAMES,
    }
    classes: set[type[_Middleware]] = set()
    names: set[str] = set()
    _validate_excluded_middleware_config(profile, **required)
    matched = {"matched_classes": classes, "matched_names": names}
    stack = _apply_excluded_middleware(stack, profile, **matched)
    stack = _apply_custom_middleware(stack, custom, core_names=core_names)
    stack = _apply_excluded_middleware(stack, profile, **matched)
    if verify:
        _verify_excluded_middleware_coverage(
            profile.excluded_middleware, classes, names, **required
        )
    if profile.excluded_tools:
        stack.append(_ToolExclusionMiddleware(excluded=profile.excluded_tools))
    return stack


def _system_prompt(profile: HarnessProfile, spec: dict[str, Any], general: bool) -> str:
    gp_profile = profile.general_purpose_subagent or GeneralPurposeSubagentProfile()
    if general and gp_profile.system_prompt is not None:
        suffix = profile.system_prompt_suffix
        return gp_profile.system_prompt + ("" if suffix is None else "\n\n" + suffix)
    return _apply_profile_prompt(profile, spec["system_prompt"])


def prepared_child_spec(
    child: PreparedChild,
    *,
    backend: Any,
    interrupt_on: dict[str, Any] | None = None,
    skills: list[str] | None = None,
    private_summary_history: bool = False,
    parent_middleware: Sequence[_Middleware] = (),
    head: Sequence[_Middleware] = (),
    tail: Sequence[_Middleware] = (),
) -> dict[str, Any]:
    """Return the installed-equivalent processed spec for one prepared child.

    ``interrupt_on`` is the creating level's raw ``interrupt_on``; ``skills``
    and ``parent_middleware`` are the root's and only feed the implicit
    ``general-purpose`` child, as in the installed graph.
    """

    spec = dict(child.spec)
    general = child.origin == "general_purpose"
    actor = spec.pop(ACTOR_ID_KEY, GENERAL_PURPOSE_ACTOR if general else None)
    child_backend = backend if actor is None else actor_backend_impl(backend, actor)
    model = spec["model"]
    if isinstance(model, str):
        raise ValueError("child_model_requires_bound_provider")
    profile = _harness_profile_for_model(model, None)
    permissions = spec.get("permissions")
    files = FilesystemMiddleware(
        backend=child_backend,
        custom_tool_descriptions=profile.tool_description_overrides,
        permissions=permissions,
    )
    told(files.tools)
    stack: list[_Middleware] = [
        files,
        (private_chat_summarizer if private_summary_history else create_summarization_middleware)(
            model, child_backend
        ),
        PatchToolCallsMiddleware(),
    ]
    core_names = {m.name for m in stack}
    if is_main(spec["tools"]):
        stack.append(RefusedCalls(saves=False))
    stack.extend(profile.materialize_extra_middleware())
    declared_middleware = parent_middleware if general else spec.get("middleware", ())
    child_skills = skills if general else (spec.get("skills") or None)
    if child_skills is None:
        child_skills = _passed_skills_sources(declared_middleware)
    if child_skills is not None:
        stack.append(SkillsMiddleware(backend=child_backend, sources=child_skills))
    append_prompt_caching_middleware(stack)
    stack.append(ToolResultBoundary())
    if general:
        slots = {m.name for m in stack}
        custom = [m for m in declared_middleware if m.name in slots]
    else:
        custom = list(declared_middleware)
        _bind_backend(custom, child_backend)
    stack = _apply_profile_middleware(
        stack,
        profile,
        [*head, *custom, *tail],
        core_names=None if general else core_names,
        verify=not general,
    )
    raw_interrupt = interrupt_on if general else spec.get("interrupt_on", interrupt_on)
    merged = _merge_fs_interrupt_on(
        _build_interrupt_on_from_permissions(permissions or [], child_backend), raw_interrupt
    )
    tools = _apply_tool_description_overrides(spec["tools"], profile.tool_description_overrides)
    processed = {
        **spec,
        "model": model,
        "tools": tools or [],
        "middleware": stack,
        "system_prompt": _system_prompt(profile, spec, general),
    }
    if merged is not None:
        processed["interrupt_on"] = merged
    return processed
