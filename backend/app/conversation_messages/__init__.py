"""A request an agent sends to another conversation its user has with it.

The user asks, in one conversation, for something to be done in another ("tell the
earlier session to add the research and update the page"). The agent finds that
conversation (``app.conversation_reference``) and sends the request with
``send_to_conversation``. The request is recorded in the target's inbox
(``app.conversation_runs.inbox``) as coming from another conversation, never as the user:
whatever it leads the target's agent to do still needs the approvals it would need.

When the run that handled the request ends, its answer is sent back once, as a reply the
sender's agent is told not to answer. A run that an agent's input started cannot send
requests, so two conversations never keep each other running.
"""

from app.conversation_reference import ConversationReferenceTool


class ConversationMessageTool(ConversationReferenceTool):
    """A root chat capability: a subagent never sends requests to other conversations."""
