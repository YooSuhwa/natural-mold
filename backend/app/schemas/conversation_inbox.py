from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

InboxSource = Literal[
    "user_message",
    "user_steer",
    "goal_followup",
    "subagent_result",
    "parent_instruction",
    "conversation_message",
    "conversation_reply",
]


class ConversationInboxItem(BaseModel):
    """One input that has not finished reaching the conversation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    # ``steer``: given to the working run; ``input``: starts a later run.
    kind: Literal["input", "steer"]
    source: InboxSource
    status: Literal["pending", "held", "needs_review"]
    # ``running``: at the run's next model call; ``held``: after the user's decision.
    placement: Literal["next_run", "running", "held"]
    text: str | None
    run_id: UUID | None
    sender_conversation_id: UUID | None
    sender_run_id: UUID | None
    sender_task_id: UUID | None
    created_at: datetime
