"""Builder v3 노드 공통 헬퍼.

- ToolMessage 페어(AIMessage + ToolMessage) 생성 — assistant-ui Tool UI용
- 진행 상황 카드 emit
- 텍스트 메시지 emit
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from pydantic import ValidationError as SchemaError

from app.agent_runtime.builder_v3.state import (
    BuilderState,
    PhaseTodo,
    get_phase_name,
    initial_todos,
)
from app.agent_runtime.builder_v3.todos import (
    PHASE_TIMELINE_TOOL,
    mark_completed_through,
    update_phase_status,
)
from app.schemas.office_appearance import OfficeAppearance
from app.schemas.office_appearance_catalog import CAPTURE_VERSION

AVATAR_CANCELLED = {"choice": "skip", "cancelled": True}
_AVATAR_FIELDS: dict[str, frozenset[str]] = {
    "confirm": frozenset(
        {"choice", "card_id", "proposal_revision", "appearance", "upload_id", "capture_version"}
    ),
    "edit": frozenset({"choice", "card_id", "proposal_revision", "appearance"}),
    "another": frozenset({"choice", "card_id", "proposal_revision"}),
    "skip": frozenset({"choice", "card_id", "proposal_revision"}),
}
_MAX_REVISION = 2_147_483_647


def make_tool_card(
    tool_name: str,
    args: dict[str, Any],
    *,
    intro_text: str = "",
) -> tuple[list[BaseMessage], str]:
    """assistant-ui가 렌더링하는 Tool UI 카드 (AIMessage + ToolMessage 페어)를 만든다.

    데이터 표시용 카드 (phase_timeline 등 결과만 보여주면 되는 경우).
    HiTL 입력 폼이 필요한 카드는 ``make_pending_tool_card`` 를 사용한다.

    Returns:
        (messages, tool_call_id)
    """
    tool_call_id = str(uuid.uuid4())
    ai_msg = AIMessage(
        content=intro_text,
        tool_calls=[{"id": tool_call_id, "name": tool_name, "args": args}],
    )
    tool_msg = ToolMessage(
        content=json.dumps(args, ensure_ascii=False),
        tool_call_id=tool_call_id,
        name=tool_name,
    )
    return [ai_msg, tool_msg], tool_call_id


def make_pending_tool_card(
    tool_name: str,
    args: dict[str, Any],
    *,
    intro_text: str = "",
) -> tuple[list[BaseMessage], str]:
    """HiTL 입력 폼용 — AIMessage(tool_calls)만 emit하고 ToolMessage는 생략한다.

    assistant-ui가 ``result === undefined`` 로 인식하여 입력 폼(요청 처리 대기)을
    렌더링하도록 하는 패턴. 사용자가 응답한 후 wait 노드에서
    ``close_pending_tool_card`` 로 ToolMessage를 추가하면 status가 complete로 전환되어
    카드가 더 이상 actionable하지 않게 된다.

    Returns:
        (messages, tool_call_id)
    """
    tool_call_id = str(uuid.uuid4())
    ai_msg = AIMessage(
        content=intro_text,
        tool_calls=[{"id": tool_call_id, "name": tool_name, "args": args}],
    )
    return [ai_msg], tool_call_id


def close_pending_tool_card(
    tool_call_id: str | None,
    tool_name: str,
    summary: str,
) -> list[BaseMessage]:
    """wait 노드 응답 처리 후 pending 카드를 close (status='complete'로 전환).

    ToolMessage(tool_call_id=...)를 emit하여 frontend의 result를 채운다.
    stale 카드가 다시 actionable해지지 않도록 한다.

    tool_call_id가 None이면 빈 리스트 반환 (no-op).
    """
    if not tool_call_id:
        return []
    return [
        ToolMessage(
            content=summary,
            tool_call_id=tool_call_id,
            name=tool_name,
        )
    ]


def parse_approval_response(response: Any) -> tuple[bool, str]:
    """approval interrupt 응답 → (approved, revision_text) 정규화.

    Phase 3/4/5 wait 노드가 공통으로 사용.
    """
    if isinstance(response, dict):
        approved = bool(response.get("approved"))
        revision = response.get("revision_message") or response.get("message") or ""
        return approved, revision
    if isinstance(response, str):
        return False, response
    return False, ""


def parse_choice_response(
    response: Any,
    *,
    prompt_keys: tuple[str, ...] = ("prompt", "auto_prompt"),
) -> tuple[str, str]:
    """phase6 image_choice/image_approval interrupt 응답 → (choice, prompt) 정규화.

    수용 형식:
    - dict: ``{"choice": "...", "prompt"|"auto_prompt": "..."}`` (canonical)
    - str: 단일 옵션 라벨 (e.g. ``"skip"``, ``"generate"``, ``"확정"``)
    - str (JSON): ``'{"choice":"skip","prompt":"..."}'`` — frontend 에서 dict
      의도로 JSON.stringify 한 페이로드가 router 어댑터의 ``respond`` 분기에서
      string 으로 전달된 경우 backward-compatible 하게 dict 분기로 fallthrough.

    JSON.parse 가 dict 가 아니거나 실패하면 평범한 string 옵션으로 취급한다.
    """
    if isinstance(response, str):
        stripped = response.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    response = parsed
            except (json.JSONDecodeError, ValueError):
                pass

    if isinstance(response, dict):
        choice = str(response.get("choice", "")).lower()
        prompt = ""
        for key in prompt_keys:
            value = response.get(key)
            if value:
                prompt = str(value)
                break
        return choice, prompt
    if isinstance(response, str):
        return response.lower(), ""
    return "", ""


def parse_question_flow_response(
    response: Any,
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """ask_user question_flow resume 응답 → (answers, labels) 정규화.

    Frontend는 현재 ``respond(message)`` contract를 유지하기 위해 structured
    selection을 JSON string으로 보낸다. Builder wait 노드는 이 값을 복원하고,
    legacy plain string 응답은 빈 structured 응답으로 돌려 backward compatibility를
    유지한다.
    """
    if isinstance(response, str):
        stripped = response.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    response = parsed
            except (json.JSONDecodeError, ValueError):
                return {}, {}

    if not isinstance(response, dict) or response.get("mode") != "question_flow":
        return {}, {}

    answers_raw = response.get("answers")
    labels_raw = response.get("labels")

    answers: dict[str, list[str]] = {}
    if isinstance(answers_raw, dict):
        for key, value in answers_raw.items():
            if isinstance(value, list):
                answers[str(key)] = [str(item) for item in value if item is not None]
            elif value is not None:
                answers[str(key)] = [str(value)]

    labels: dict[str, str] = {}
    if isinstance(labels_raw, dict):
        for key, value in labels_raw.items():
            if isinstance(value, list):
                labels[str(key)] = ", ".join(str(item) for item in value if item is not None)
            elif value is not None:
                labels[str(key)] = str(value)

    return answers, labels


def build_approval_result(
    *,
    state: BuilderState,
    approved: bool,
    revision: str,
    pending_tc_id: str | None,
    tool_name: str,
    phase_id: int,
    next_phase: int,
    completion_message: str,
    revision_default: str,
    clear_field: str,
) -> dict[str, Any]:
    """phase 3/4/5 approval 응답을 dict로 변환 (라우팅은 conditional_edges가).

    승인 시: completion 메시지 + ``current_phase`` 전진 + 카드 close.
    수정 시: ``last_revision_message`` 만 set + 카드 close. **list 형 필드 (tools,
    middlewares) 는 clear 하지 않는다** — 다음 self-loop 의 추천기가 직전
    값을 "수정 대상" 컨텍스트로 LLM 에 전달해 사용자 한정 표현 ("이것만"
    등) 을 정확히 반영하기 위함. ``system_prompt`` 같은 단일 텍스트 필드는
    clear 해 강제 재생성.
    """
    if approved:
        close_msgs = close_pending_tool_card(pending_tc_id, tool_name, "승인됨")
        complete_msgs = build_phase_complete(phase_id, ensure_todos(state), completion_message)
        return {
            "messages": [*close_msgs, *complete_msgs],
            "current_phase": next_phase,
            "last_revision_message": None,
            "pending_tool_call_id": None,
        }

    revision_text = revision or revision_default
    close_msgs = close_pending_tool_card(pending_tc_id, tool_name, f"수정 요청: {revision_text}")
    result: dict[str, Any] = {
        "messages": close_msgs,
        "last_revision_message": revision_text,
        "pending_tool_call_id": None,
    }
    if clear_field not in ("tools", "middlewares"):
        result[clear_field] = None
    return result


def build_phase_intro(phase_id: int, todos: list[PhaseTodo] | None) -> list[BaseMessage]:
    """Phase 진입 시 표시할 메시지: 진행 상황 카드(in_progress) + 짧은 인사."""
    new_todos = update_phase_status(todos, phase_id, "in_progress")
    msgs, _ = make_tool_card(
        PHASE_TIMELINE_TOOL,
        {"todos": [dict(t) for t in new_todos]},
        intro_text=f"이제 Phase {phase_id}: {get_phase_name(phase_id)}을 진행하겠습니다.",
    )
    return msgs


def build_phase_complete(
    phase_id: int,
    todos: list[PhaseTodo] | None,
    summary_text: str,
) -> list[BaseMessage]:
    """Phase 완료 시: 완료 처리된 진행 상황 카드 + 요약 메시지."""
    new_todos = mark_completed_through(todos, phase_id)
    msgs, _ = make_tool_card(
        PHASE_TIMELINE_TOOL,
        {"todos": [dict(t) for t in new_todos]},
        intro_text=summary_text,
    )
    return msgs


def _extract_text_from_content(content: Any) -> str:
    """LangChain Message.content (str | list[block]) → plain string.

    Anthropic multi-block content (e.g. [{"type": "text", "text": "..."}, ...])
    를 raw stringify 대신 텍스트 블록만 추출한다.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content) if content is not None else ""


def get_last_user_text(state: BuilderState) -> str:
    """state.messages에서 마지막 HumanMessage 텍스트를 가져온다."""
    for msg in reversed(state.get("messages") or []):
        if isinstance(msg, HumanMessage):
            return _extract_text_from_content(msg.content)
    return ""


def ensure_todos(state: BuilderState) -> list[PhaseTodo]:
    return state.get("todos") or initial_todos()


def updated_todos_after(phase_id: int, todos: list[PhaseTodo] | None) -> list[PhaseTodo]:
    """Phase X 완료 후의 todos: 1..X completed, X+1 in_progress 후보(pending 유지)."""
    return mark_completed_through(todos, phase_id)


def normalized_appearance(value: Any) -> dict[str, str] | None:
    try:
        appearance = OfficeAppearance.model_validate(value)
    except SchemaError:
        return None
    outfit = appearance.model_dump()
    outfit["tint"] = outfit["tint"].lower()
    return outfit


def _json_object(response: Any) -> dict[str, Any] | None:
    if isinstance(response, dict):
        return response
    if not isinstance(response, str):
        return None
    try:
        parsed = json.loads(response)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _card_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return None
    return str(parsed) if str(parsed) == value.lower() else None


def read_avatar_answer(response: Any) -> dict[str, Any] | None:
    answer = _json_object(response)
    if answer is None:
        return None
    if answer == AVATAR_CANCELLED:
        return {"choice": "skip", "cancelled": True}
    choice = answer.get("choice")
    fields = _AVATAR_FIELDS.get(choice) if isinstance(choice, str) else None
    if fields is None or set(answer) != fields:
        return None
    card_id = _card_id(answer["card_id"])
    revision = answer["proposal_revision"]
    if card_id is None or type(revision) is not int or not 1 <= revision < _MAX_REVISION:
        return None
    result: dict[str, Any] = {
        "choice": choice,
        "cancelled": False,
        "card_id": card_id,
        "proposal_revision": revision,
    }
    if "appearance" in fields:
        appearance = normalized_appearance(answer["appearance"])
        if appearance is None:
            return None
        result["appearance"] = appearance
    if choice == "confirm":
        upload_id, capture_version = answer["upload_id"], answer["capture_version"]
        if upload_id is None and capture_version is None:
            result.update(upload_id=None, capture_version=None)
        elif (
            isinstance(upload_id, str)
            and 0 < len(upload_id) <= 64
            and type(capture_version) is int
            and 1 <= capture_version <= CAPTURE_VERSION
        ):
            result.update(upload_id=upload_id, capture_version=capture_version)
        else:
            return None
    return result


def avatar_answer_conflict(answer: dict[str, Any], pending: dict[str, Any]) -> str | None:
    if answer.get("cancelled"):
        return None
    if answer["card_id"] != pending.get("card_id") or answer["proposal_revision"] != pending.get(
        "proposal_revision"
    ):
        return "The avatar card has changed"
    if answer["choice"] == "confirm" and answer["appearance"] != normalized_appearance(
        pending.get("appearance")
    ):
        return "The confirmed appearance differs from the card"
    return None


def avatar_upload_name(card_id: str, revision: int) -> str:
    return f"{card_id}-r{revision}"


def parse_avatar_response(
    response: Any,
    pending: dict[str, Any],
    *,
    read_upload: Any,
) -> dict[str, Any] | None:
    answer = read_avatar_answer(response)
    if answer is None or avatar_answer_conflict(answer, pending) is not None:
        return None
    if answer["choice"] != "confirm":
        return answer
    name = avatar_upload_name(answer["card_id"], answer["proposal_revision"])
    record = read_upload(name) if answer["upload_id"] == name else None
    uploaded = (
        isinstance(record, dict)
        and record.get("appearance") == answer["appearance"]
        and record.get("capture_version") == answer["capture_version"]
    )
    return {
        **answer,
        "upload_id": name if uploaded else None,
        "capture_version": answer["capture_version"] if uploaded else None,
        "uploaded": uploaded,
    }
