"""First-response suggestions are inert until the user confirms through the application."""

from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agent_runtime.runtime.tool_texts import PROPOSE_FIELDS

NAME = "moldy_propose_work"


class ProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["self", "delegate", "briefing", "monitor"] = Field(
        description=PROPOSE_FIELDS["kind"],
    )
    researcher: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description=PROPOSE_FIELDS["researcher"],
    )
    recurrence: Literal["daily", "weekdays"] | None = Field(
        default=None,
        description=PROPOSE_FIELDS["recurrence"],
    )
    local_time: str | None = Field(
        default=None,
        description=PROPOSE_FIELDS["local_time"],
        pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$",
    )

    @model_validator(mode="after")
    def shape(self):
        if self.kind != "delegate" and self.researcher is not None:
            raise ValueError("unexpected researcher")
        if self.kind == "briefing":
            if not self.recurrence or not self.local_time:
                raise ValueError("missing schedule")
        elif self.recurrence or self.local_time:
            raise ValueError("unexpected schedule")
        return self


def first_choice(state, call) -> bool:
    messages = state.get("messages") if isinstance(state, dict) else None
    if not messages or len(messages) < 2:
        return False
    user, answer = messages[-2:]
    return (
        isinstance(user, HumanMessage)
        and isinstance(answer, AIMessage)
        and len(answer.tool_calls) == 1
        and not answer.invalid_tool_calls
        and bool(call.get("id"))
        and all(answer.tool_calls[0].get(k) == call.get(k) for k in ("name", "id", "args"))
    )
