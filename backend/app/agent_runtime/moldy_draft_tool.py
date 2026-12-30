import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from langchain.agents.middleware.types import ModelRequest, ToolCallRequest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.approvals.moldy_access import DRAFT, DRAFT_RISK, draft_decision
from app.approvals.tool_modes import ToolApprovalPlan
from app.chat_recovery.fence import current_run_fence, open_run_session
from app.chat_recovery.receipts import ToolDispatch
from app.exceptions import AppError
from app.guardrails.tool_risk import ToolRiskPolicy
from app.tools.risk import RISK_METADATA_KEY, risk_metadata_dict

PROMPT = """사용자가 본인의 ‘내 초안’에 새 텍스트 사본 저장을 직접 요청한 경우에만
moldy_save_private_draft를 단독으로 한 번 호출하세요. 입력은 text 하나뿐입니다.
저장할 문장을 지정했다면 맞춤법, 어미, 문장 부호, 줄바꿈까지 그대로 복사하고 고쳐 쓰지 마세요.
기존 문서를 수정하거나 공개·전송하지 않습니다. 단순 작성과 수정안 요청은 대화로 답변하세요.
saved=true일 때만 ‘더보기 → 내 초안’에서 확인할 수 있다고 답하세요. 식별자와 도구 응답은
그대로 보여 주지 마세요. 저장 여부가 불확실하거나 실패하면 다시 호출하지 마세요."""


def _outcome(message: ToolMessage) -> str:
    try:
        value = json.loads(message.content) if isinstance(message.content, str) else None
        if isinstance(value, dict):
            if value.get("saved") is True and message.status == "success":
                if isinstance(value.get("draft_id"), str) and UUID(value["draft_id"]).int:
                    return "saved"
            elif value.get("code") in ("ACCESS_CHANGED", "ACCESS_READ_ONLY"):
                return "denied"
    except (ValueError, RecursionError):
        pass
    return "unknown"


def _notice(messages: Sequence[AnyMessage], denied: bool) -> AIMessage:
    prompt = next((m.text for m in reversed(messages) if isinstance(m, HumanMessage)), "")
    if any("가" <= char <= "힣" for char in prompt):
        text = (
            "현재 권한으로는 저장이 제한되어 사본을 저장하지 않았어요."
            if denied
            else "저장 여부를 확인하지 못했어요. 먼저 더보기에서 ‘내 초안’을 확인해 주세요."
        )
    else:
        text = (
            "Your current access does not allow saving this draft. No copy was saved."
            if denied
            else "I couldn't confirm the save. Check My drafts under More before trying again."
        )
    return AIMessage(content=text)


def for_model(request: ModelRequest) -> ModelRequest | AIMessage:
    messages = list(request.messages)
    changed = False
    for index, item in enumerate(messages):
        if not isinstance(item, ToolMessage) or item.name != DRAFT:
            continue
        status = _outcome(item)
        if status != "saved" and index == len(messages) - 1:
            return _notice(messages, status == "denied")
        messages[index] = item.model_copy(
            update={
                "content": '{"saved":true}' if status == "saved" else '{"saved":false}',
                "artifact": None,
            }
        )
        changed = True
    return request.override(messages=messages) if changed else request


class DraftArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)
    text: str = Field(strict=True, min_length=1, max_length=12000)


class DraftTool(StructuredTool):
    pass


_current: ContextVar[tuple[ToolDispatch, DraftArguments] | None] = ContextVar(
    "moldy_draft_call", default=None
)


def valid(request: ToolCallRequest) -> bool:
    from app.agent_runtime.delegated_child_control import active_child, current_delegation_id

    fence = current_run_fence()
    if (
        not fence
        or not fence.main_draft
        or not fence.main_tool_owner
        or fence.contract_version != 1
        or active_child()
        or current_delegation_id()
        or type(request.tool) is not DraftTool
        or request.tool.name != DRAFT
        or request.tool.args_schema is not DraftArguments
        or request.tool_call.get("name") != DRAFT
    ):
        return False
    try:
        DraftArguments.model_validate(request.tool_call.get("args"))
    except ValidationError:
        return False
    return True


@contextmanager
def dispatched(request: ToolCallRequest, call: ToolDispatch) -> Iterator[None]:
    if type(request.tool) is not DraftTool:
        yield
        return
    args = DraftArguments.model_validate(request.tool_call.get("args"))
    token = _current.set((call, args))
    try:
        yield
    finally:
        _current.reset(token)


def tool() -> DraftTool:
    async def save(text: str) -> str:
        from app.chat_recovery.moldy_draft_execution import save_copy

        fence = current_run_fence()
        current = _current.get()
        if not fence or not current or current[1].text != text:
            return '{"saved":false,"code":"ACCESS_CHANGED"}'
        try:
            async with open_run_session(fence) as db:
                draft_id = await save_copy(db, fence, current[0], text)
        except AppError as exc:
            return json.dumps({"saved": False, "code": exc.code})
        return json.dumps({"saved": True, "draft_id": str(draft_id)})

    result = DraftTool.from_function(
        coroutine=save,
        name=DRAFT,
        description=(
            "Save a new private text copy in the user's own Moldy inbox only on explicit request. "
            "Copy any supplied text verbatim, including punctuation and line breaks. "
            "Call alone once per turn. Never edit, share, run code, or accept paths. "
            "On success refer to More > My drafts without quoting an internal ID."
        ),
        args_schema=DraftArguments,
        metadata={
            RISK_METADATA_KEY: risk_metadata_dict(
                DRAFT_RISK, allowed_decisions=["approve", "reject"], trigger_safe=False
            )
        },
    )
    if not isinstance(result, DraftTool):
        raise TypeError("invalid_draft_tool")
    return result


def apply_access(
    tools: Sequence[BaseTool],
    interrupts: dict[str, Any] | bool | None,
    plan: ToolApprovalPlan | None,
    company: ToolRiskPolicy | None,
    *,
    guard_approval: bool,
) -> dict[str, Any] | bool | None:
    fence = current_run_fence()
    if (
        fence
        and fence.main_tool_owner
        and fence.main_draft is None
        and isinstance(interrupts, dict)
        and any(type(t) is DraftTool for t in tools)
    ):
        return {name: value for name, value in interrupts.items() if name != DRAFT}
    if (
        not fence
        or fence.main_draft != "full"
        or not fence.main_tool_owner
        or fence.resume_parent
        or guard_approval
        or not isinstance(interrupts, dict)
        or DRAFT not in interrupts
        or not draft_decision(plan or ToolApprovalPlan("chat", company=company)).eligible
    ):
        return interrupts
    matches = [t for t in tools if t.name == DRAFT]
    if len(matches) != 1 or type(matches[0]) is not DraftTool:
        return interrupts
    return {name: value for name, value in interrupts.items() if name != DRAFT}
