"""HiTL ``interrupt_on`` 정책 조립 (BE-S10 분리).

CLAUDE.md 의 HiTL 기본 인터럽트 규칙이 참조하는
``_default_interrupt_on_from_tools`` 가 이 모듈에 있다 — 위험 메타데이터가
있는 도구는 별도 미들웨어 설정 없이 기본 ``interrupt_on`` 정책이 붙는다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from langchain_core.tools import BaseTool

from app.agent_runtime.tools.room_question import is_room_question_tool
from app.tools.keys import ref_of
from app.tools.risk import (
    default_deepagents_interrupt_policy,
    interrupt_policy_for_tool,
    merge_interrupt_policies,
)


def saved_interrupt_on(middleware_configs: Iterable[Mapping[str, Any]] | None) -> dict[str, Any]:
    """The entries saved in the agent's ``human_in_the_loop`` middleware, as saved."""

    for mw_config in middleware_configs or []:
        if mw_config.get("type") != "human_in_the_loop":
            continue
        explicit = mw_config.get("params", {}).get("interrupt_on")
        return dict(explicit) if isinstance(explicit, dict) else {}
    return {}


def under_run_names(entries: Mapping[str, Any], tools: Iterable[BaseTool | str]) -> dict[str, Any]:
    """``entries`` with each tool's saved ask also under the name the run calls it by.

    ``interrupt_on`` is keyed by that name, but a saved entry may name the tool by its key
    or by the name it had before the run renamed it (two linked MCP servers listing the same
    name, ``app.tools.keys``), as ``tool_modes`` reads a legacy ask. An ask under any of the
    three applies: a ``False`` under one never cancels an ask under another. A bare name is
    one of Deep Agents' own tools, which Deep Agents adds to the run itself (its key is
    ``builtin:<name>``).
    """

    found = dict(entries)
    for tool in tools:
        ref = ref_of(tool)
        name = tool if isinstance(tool, str) else tool.name
        asks = [entries[one] for one in (name, ref.key, ref.name) if entries.get(one)]
        if asks:
            found[name] = asks[0]
    return found


def _default_interrupt_on_from_tools(tools: list[BaseTool]) -> dict[str, Any]:
    """Build the minimum HITL policy from attached tool risk metadata."""

    policy = default_deepagents_interrupt_policy()
    for tool in tools:
        policy.update(interrupt_policy_for_tool(tool))
    return policy


def _build_interrupt_on_policy(
    middleware_configs: list[dict[str, Any]] | None,
    tools: list[BaseTool],
    *,
    include_ask_user: bool,
    is_trigger_mode: bool,
) -> dict[str, Any] | None:
    """Build the DeepAgents top-level ``interrupt_on`` policy.

    DeepAgents propagates top-level HITL policy to its built-in subagent
    middleware. Keep the policy out of the explicit middleware list so
    ``ask_user`` and delegated tool calls share the same standard path.
    """

    if is_trigger_mode:
        return None

    interrupt_on: dict[str, Any] = _default_interrupt_on_from_tools(tools)
    explicit = saved_interrupt_on(middleware_configs)
    if explicit:
        # Deep Agents' own tools (``write_file``…) are not in ``tools``.
        named = [*tools, *default_deepagents_interrupt_policy()]
        interrupt_on = merge_interrupt_policies(interrupt_on, under_run_names(explicit, named))

    policy = dict(interrupt_on or {})
    # A Room question interrupts inside its server-owned tool. A generic HITL
    # responder would park before the tool and would have no native question to answer.
    if include_ask_user and not any(is_room_question_tool(tool) for tool in tools):
        policy.setdefault("ask_user", {"allowed_decisions": ["respond"]})
    return policy or None
