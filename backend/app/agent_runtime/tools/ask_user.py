"""ask_user — 사용자에게 질문하고 응답을 기다리는 도구.

LangGraph interrupt()를 사용하여 그래프 실행을 일시정지하고,
사용자의 응답을 받은 후 Command(resume=)로 재개한다.
"""

from typing import Any, Literal

from langchain_core.tools import StructuredTool
from langgraph.types import interrupt
from pydantic import BaseModel, Field, model_validator

from app.agent_runtime.runtime.tool_texts import ASK, ASK_SCHEMA


class AskUserOption(BaseModel):
    """Serializable option item for ask_user v2 payloads."""

    id: str | None = None
    label: str
    description: str | None = None
    disabled: bool | None = None


class AskUserQuestion(BaseModel):
    """One step in a question_flow payload."""

    id: str | None = None
    label: str | None = None
    question: str | None = None
    type: Literal["single_select", "multi_select", "text"] | None = None
    options: list[str | AskUserOption] | None = None
    required: bool | None = None


class AskUserInput(BaseModel):
    """Backward-compatible schema for the canonical ask_user tool."""

    question: str | None = None
    options: list[str | AskUserOption] | None = None
    mode: Literal["question_flow", "option_list"] | None = None
    title: str | None = None
    questions: list[AskUserQuestion] | None = None
    minSelections: int | None = Field(default=None, ge=0)  # noqa: N815 — tool schema wire contract
    maxSelections: int | None = Field(default=None, ge=1)  # noqa: N815 — tool schema wire contract

    @model_validator(mode="after")
    def _validate_shape(self) -> "AskUserInput":
        if self.mode is None and not self.question and not self.questions:
            raise ValueError("ask_user requires question when mode is omitted")
        if self.mode == "question_flow" and not self.questions:
            raise ValueError("question_flow mode requires questions")
        if self.mode == "option_list" and not self.options:
            raise ValueError("option_list mode requires options")
        if (
            self.minSelections is not None
            and self.maxSelections is not None
            and self.minSelections > self.maxSelections
        ):
            raise ValueError("minSelections cannot be greater than maxSelections")
        return self


def _extract_respond_message(response: object) -> str:
    """Return the user's message from LangChain's standard HITL resume shape."""

    if isinstance(response, dict):
        decisions = response.get("decisions")
        if isinstance(decisions, list):
            for decision in decisions:
                if not isinstance(decision, dict):
                    continue
                if decision.get("type") == "respond":
                    message = decision.get("message")
                    if isinstance(message, str):
                        return message
                    if message is not None:
                        return str(message)
    return str(response)


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, list):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _to_jsonable(item) for key, item in value.items() if item is not None}
    return value


def _build_interrupt_payload(
    *,
    question: str | None,
    options: list[str | AskUserOption] | None,
    mode: Literal["question_flow", "option_list"] | None,
    title: str | None,
    questions: list[AskUserQuestion] | None,
    minSelections: int | None,  # noqa: N803 — mirrors tool schema wire contract
    maxSelections: int | None,  # noqa: N803 — mirrors tool schema wire contract
) -> dict[str, Any]:
    if mode is None:
        return {
            "type": "ask_user",
            "question": question or "",
            "options": _to_jsonable(options or []),
        }

    payload: dict[str, Any] = {"type": "ask_user", "mode": mode}
    for key, value in {
        "title": title,
        "question": question,
        "questions": questions,
        "options": options,
        "minSelections": minSelections,
        "maxSelections": maxSelections,
    }.items():
        if value is not None:
            payload[key] = _to_jsonable(value)
    return payload


def _ask(
    question: str | None = None,
    options: list[str | AskUserOption] | None = None,
    mode: Literal["question_flow", "option_list"] | None = None,
    title: str | None = None,
    questions: list[AskUserQuestion] | None = None,
    minSelections: int | None = None,  # noqa: N803 — mirrors tool schema wire contract
    maxSelections: int | None = None,  # noqa: N803 — mirrors tool schema wire contract
) -> str:
    if mode is None and questions and not question:
        mode = "question_flow"
    response = interrupt(
        _build_interrupt_payload(
            question=question,
            options=options,
            mode=mode,
            title=title,
            questions=questions,
            minSelections=minSelections,
            maxSelections=maxSelections,
        )
    )
    return _extract_respond_message(response)


class _AskUser(StructuredTool):
    """The model is offered the short form. A call in an older form still runs."""

    @property
    def tool_call_schema(self) -> dict[str, Any]:
        return ASK_SCHEMA


ask_user = _AskUser(name="ask_user", description=ASK, args_schema=AskUserInput, func=_ask)
