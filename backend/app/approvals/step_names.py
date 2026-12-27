"""The graph node names of the approval step, for everything that looks for it.

LangChain names a middleware's node ``<middleware>.<hook>``; a paused run and its checkpoint
carry that name, so it is part of what a later version must still find.
"""

from __future__ import annotations

from typing import Final

HITL_SLOT: Final = "HumanInTheLoopMiddleware"
"""The approval step Deep Agents installs (and the slot that keeps it from adding one)."""
APPROVAL_NAME: Final = "GuardedApprovalMiddleware"
"""The approval step that runs after the connection guard."""

HITL_NODE: Final = f"{HITL_SLOT}.after_model"
APPROVAL_NODE: Final = f"{APPROVAL_NAME}.after_model"
APPROVAL_NODES: Final = frozenset({HITL_NODE, APPROVAL_NODE})

__all__ = ["APPROVAL_NAME", "APPROVAL_NODE", "APPROVAL_NODES", "HITL_NODE", "HITL_SLOT"]
