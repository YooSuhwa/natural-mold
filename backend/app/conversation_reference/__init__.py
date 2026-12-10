"""An agent's read-only view of its user's earlier conversations with the same agent.

The agent finds a conversation or a file it produced by title or name and reads it, without
the user attaching anything. The reach is narrower than what the user can attach by hand:
the same organization, the same owner and the same agent, ordinary conversations only.
"""

from langchain_core.tools import StructuredTool


class ConversationReferenceTool(StructuredTool):
    """A root chat capability bound to its runner, never inherited by a child agent."""
