"""HiTL resume decision schemas (moved out of ``schemas.conversation``; G-06)."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


class Decision(BaseModel):
    """단일 tool_call에 대한 인간 결정.

    LangChain ``HumanInTheLoopMiddleware``의 ``HITLResponse.decisions[i]``와
    동일 shape (1:1 매칭). router에서 검증한 뒤 ``model_dump(exclude_none=True)``
    로 dict 직렬화하여 ``Command(resume={"decisions": [dict, ...]})``로 송신한다
    (LangChain 미들웨어는 ``NotRequired`` TypedDict를 받음).

    - ``approve``: 추가 필드 없음.
    - ``edit``: ``edited_action={"name": str, "args": dict}`` 필수.
    - ``reject``: ``message`` 선택 (없으면 미들웨어가 기본 메시지 생성).
    - ``respond``: ``message`` 필수 (synthetic ToolMessage content).
    """

    type: Literal["approve", "edit", "reject", "respond"]
    edited_action: dict[str, Any] | None = None  # type=edit 시 필수
    message: str | None = None  # type=respond 시 필수, type=reject 시 선택
    # auth_required only (G-06): the re-ask being answered, so a stale one is refused.
    attempt: int | None = None

    @model_validator(mode="after")
    def _validate_payload_for_type(self) -> Decision:
        if self.type == "edit" and self.edited_action is None:
            raise ValueError("Decision(type='edit') requires 'edited_action'")
        if self.type == "respond" and self.message is None:
            raise ValueError("Decision(type='respond') requires 'message'")
        return self


class ResumeRequest(BaseModel):
    """HiTL resume 요청. LangChain ``HITLResponse`` 호환 표준 wire."""

    decisions: list[Decision]


def _canonical_sdk_response(response: Any) -> Any:
    """The JS SDK emits both spellings of edited_action on the wire."""
    if not isinstance(response, dict) or not isinstance(response.get("decisions"), list):
        return response
    decisions = []
    for decision in response["decisions"]:
        if (
            isinstance(decision, dict)
            and decision.get("type") == "edit"
            and "editedAction" in decision
            and "edited_action" in decision
            and json.dumps(decision["editedAction"], sort_keys=True)
            == json.dumps(decision["edited_action"], sort_keys=True)
        ):
            decision = {key: value for key, value in decision.items() if key != "editedAction"}
        decisions.append(decision)
    return {**response, "decisions": decisions}


ProtocolInterruptResponse = Annotated[Any, AfterValidator(_canonical_sdk_response)]


class InputRespondEntry(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    namespace: list[str] = Field(default_factory=list)
    interrupt_id: str
    response: ProtocolInterruptResponse


class InputRespondParams(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    namespace: list[str] | None = None
    interrupt_id: str | None = None
    response: ProtocolInterruptResponse = None
    responses: list[InputRespondEntry] | None = Field(default=None, min_length=1)
