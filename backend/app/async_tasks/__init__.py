"""Background work an agent starts for itself.

The agent starts a connected subagent with ``start_async_task`` and answers the user while
it works. The subagent runs as its own run in a hidden conversation, on a run worker. When
it ends, the result is recorded in the starting conversation's inbox
(``app.conversation_runs.inbox``) and reaches the agent once, whatever that conversation is
doing. The record is the independent job the user can also start from the chat screen
(``IndependentChatJob``); ``origin`` says who started it.

* ``service``: start, look at, redirect and stop a task.
* ``results``: hand a finished task's result to its parent, and stop tasks that ran too long.
* ``tools``: the five tools the root chat agent gets.
"""

from app.conversation_reference import ConversationReferenceTool


class AsyncTaskTool(ConversationReferenceTool):
    """A root chat capability: a subagent never starts background work of its own."""
