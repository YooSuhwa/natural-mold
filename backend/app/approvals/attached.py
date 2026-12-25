"""Links an editor adds to someone else's agent ask first (ADR-023).

A tool, MCP tool or skill carries an approval default its own owner chose. The agent's
owner did not choose it, so it must not lift the ask when their runs reach the link. Who
added a link is on its row (``delegated_by``), so every run decides it anew, conversations
that already pinned their settings included; the agent's own setting for the tool still
comes first, which is how the owner lifts it. What the agent's owner owns, platform tools
and read-only tools keep following the usual defaults.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.authz.runtime import runtime_authz
from app.tools.keys import ASKS_FIRST


def asks_first(agent: Any, link: Any, resource: Any) -> dict[str, bool]:
    """The tool or skill config entry of a link somebody other than the owner added;
    ``resource`` is the row that has an owner (an MCP tool's server)."""
    if (
        link.delegated_by in (None, agent.user_id)
        or resource.is_system
        or resource.user_id == agent.user_id
        or runtime_authz().mode != "enforce"
    ):
        return {}
    return {ASKS_FIRST: True}


def agent_skills(agent: Any, links: Iterable[Any]) -> list[dict[str, Any]]:
    """The runtime descriptors of the agent's skill ``links``, marked where they ask first."""
    from app.skills.runtime import build_skills_for_agent

    return [
        {**found, **asks_first(agent, link, link.skill)}
        for link in links
        for found in build_skills_for_agent([link])
    ]
