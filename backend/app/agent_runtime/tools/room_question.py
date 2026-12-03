"""Ask the original Room requester a text or single-choice question."""

from typing import Annotated

from langchain_core.tools import tool
from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_question_fields import (
    MAX_OPTION_CHARS,
    MAX_OPTIONS,
    MAX_QUESTION_CHARS,
    parse_room_question_args,
)


class RoomQuestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    options: list[Annotated[str, Field(min_length=1, max_length=MAX_OPTION_CHARS)]] = Field(
        default_factory=list,
        max_length=MAX_OPTIONS,
        description="Two or more distinct choices for a single selection; omit for free text.",
    )


@tool("ask_user", args_schema=RoomQuestionInput)
def room_ask_user(question: str, options: list[str] | None = None) -> str:
    """Ask the requester a clarifying question, optionally offering a list of single choices."""
    fields = parse_room_question_args(
        {"question": question, **({"options": options} if options else {})}
    )
    response = interrupt({"type": "ask_user", **fields})
    if isinstance(response, dict) and response.keys() == {"decisions"}:
        decisions = response["decisions"]
        if isinstance(decisions, list) and len(decisions) == 1:
            entry = decisions[0]
            if (
                isinstance(entry, dict)
                and entry.keys() == {"type", "message"}
                and entry["type"] == "respond"
                and isinstance(entry["message"], str)
                and 0 < len(entry["message"]) <= MAX_QUESTION_CHARS
                and (not options or entry["message"] in options)
            ):
                return entry["message"]
    raise GateRejected(GateReason.INVALID_ADMISSION)


def is_room_question_tool(candidate: object) -> bool:
    return candidate is room_ask_user
