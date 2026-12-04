"""Who put an input into a conversation.

``user_message`` and ``user_steer`` are what the conversation's user typed. Every other
source is an agent: its text is shown to the model as coming from that agent and is never
the user's approval of anything.
"""

from __future__ import annotations

from typing import Final, Literal

from app.models.conversation import ROOM_SOURCE

WebInputPath = Literal["web_ingress", "other_web_ingress", "room_ingress"]


def web_input_path(conversation_source: str, runtime_profile: str) -> WebInputPath:
    if conversation_source == ROOM_SOURCE:
        return "room_ingress"
    # The skill builder creates a draft and promotes it to ui like a normal chat.
    if conversation_source in ("ui", "draft") and runtime_profile == "standard":
        return "web_ingress"
    return "other_web_ingress"


AgentSource = Literal[
    "subagent_result", "parent_instruction", "conversation_message", "conversation_reply"
]
USER_STEER: Final = "user_steer"
SUBAGENT_RESULT: Final = "subagent_result"
PARENT_INSTRUCTION: Final = "parent_instruction"
CONVERSATION_MESSAGE: Final = "conversation_message"
CONVERSATION_REPLY: Final = "conversation_reply"
AGENT_SOURCES: Final[frozenset[str]] = frozenset(
    {SUBAGENT_RESULT, PARENT_INSTRUCTION, CONVERSATION_MESSAGE, CONVERSATION_REPLY}
)
# Captured on a run when it is accepted: the run takes agent input at a model call.
INBOX_DELIVERY: Final = "chat.inbox_delivery"
