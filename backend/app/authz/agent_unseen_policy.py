"""Runtime policy entries that name a link the agent answer does not show (ADR-023).

Tool approval and background subagent settings are kept by resource id. The answer leaves
out the entries whose link it left out, and a save puts back the stored ones the screen
therefore could not send."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any, Final
from uuid import UUID

from app.agent_runtime.runtime_policy import RuntimePolicyV1

_LINKED: Final = ("tool:", "mcp:", "skill:", "agent:")


def _linked_id(key: str) -> str | None:
    return key.partition(":")[2] if key.startswith(_LINKED) else None


def _entries(policy: RuntimePolicyV1) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    approval, background = policy.tool_approval, policy.async_subagents
    return approval.tools if approval else {}, background.agents if background else {}


def _with_entries(
    policy: RuntimePolicyV1, tools: Mapping[str, Any], agents: Mapping[str, Any]
) -> RuntimePolicyV1:
    raw = policy.model_dump(mode="json", exclude_none=True)
    for section, name, found in (
        ("tool_approval", "tools", tools),
        ("async_subagents", "agents", agents),
    ):
        if found or section in raw:
            entries = {
                key: value.model_dump(mode="json", exclude_none=True)
                for key, value in found.items()
            }
            raw[section] = {**raw.get(section, {}), name: entries}
    return RuntimePolicyV1.model_validate(raw)


def _named(shown: Collection[UUID]) -> Callable[[str | None], bool]:
    ids = {str(one) for one in shown}
    return lambda found: found is None or found in ids


def shown_policy(policy: RuntimePolicyV1 | None, shown: Collection[UUID]) -> RuntimePolicyV1 | None:
    """``policy`` without the entries of links that are not among ``shown``."""
    if policy is None:
        return None
    seen = _named(shown)
    tools, agents = _entries(policy)
    kept_tools = {key: value for key, value in tools.items() if seen(_linked_id(key))}
    kept_agents = {key: value for key, value in agents.items() if seen(key)}
    if len(kept_tools) == len(tools) and len(kept_agents) == len(agents):
        return policy
    return _with_entries(policy, kept_tools, kept_agents)


def restored_policy(
    sent: RuntimePolicyV1 | None, stored: Any, shown: Collection[UUID]
) -> RuntimePolicyV1 | None:
    """``sent`` with the ``stored`` entries ``shown_policy`` had left out of the answer."""
    if stored is None:
        return sent
    seen = _named(shown)
    kept_tools, kept_agents = _entries(RuntimePolicyV1.model_validate(stored))
    policy = sent or RuntimePolicyV1(version=1)
    tools, agents = _entries(policy)
    lost_tools = {
        key: value
        for key, value in kept_tools.items()
        if key not in tools and not seen(_linked_id(key))
    }
    lost_agents = {
        key: value for key, value in kept_agents.items() if key not in agents and not seen(key)
    }
    if not lost_tools and not lost_agents:
        return sent
    return _with_entries(policy, {**tools, **lost_tools}, {**agents, **lost_agents})
