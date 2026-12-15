"""Ask the original Room requester a question, with optional suggested answers."""

from typing import Annotated, Literal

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
        description=(
            "Omit options for an open answer, quantity or date. For a choice, provide at least "
            "two distinct, concrete alternatives. The form already provides a text field for "
            "single answers. Never add a placeholder such as 'Other' or 'Enter manually'."
        ),
    )


class MultiRoomQuestionInput(RoomQuestionInput):
    mode: Literal["multi_select"] | None = Field(
        default=None, description="Allow several choices when more than one answer may apply."
    )
    min_selections: int | None = Field(default=None, ge=1, le=MAX_OPTIONS, strict=True)
    max_selections: int | None = Field(default=None, ge=2, le=MAX_OPTIONS, strict=True)


def _ask(question: str, options: list[str] | None, **selection: object) -> str:
    """Ask the requester a clarifying question, optionally offering suggested answers."""
    fields = parse_room_question_args(
        {"question": question, **({"options": options} if options else {}), **selection}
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
            ):
                return entry["message"]
    raise GateRejected(GateReason.INVALID_ADMISSION)


@tool("ask_user", args_schema=RoomQuestionInput)
def room_ask_user(question: str, options: list[str] | None = None) -> str:
    """Ask the requester when an essential fact is missing or they request a question.

    If the available facts suffice, deliver the requested result and omit optional details.
    Use this tool for required clarifications. Omit options for a number or a free-form reply.
    """
    return _ask(question, options)


@tool("ask_user", args_schema=MultiRoomQuestionInput)
def room_ask_user_with_multiple_choices(
    question: str,
    options: list[str] | None = None,
    mode: Literal["multi_select"] | None = None,
    min_selections: int | None = None,
    max_selections: int | None = None,
) -> str:
    """Ask for essential missing information or an explicitly requested choice.

    For short writing tasks, draft from the supplied facts and leave out optional details.
    Ask for concrete values you need. Omit options for a number or a free-form reply.
    After the answer, finish the requested work. If essential information is still missing,
    use this tool to ask again.
    """
    selection = {"mode": mode, "min_selections": min_selections, "max_selections": max_selections}
    return _ask(
        question, options, **{key: value for key, value in selection.items() if value is not None}
    )


def is_room_question_tool(candidate: object) -> bool:
    return candidate is room_ask_user or candidate is room_ask_user_with_multiple_choices
