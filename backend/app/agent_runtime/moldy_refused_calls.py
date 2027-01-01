"""Calls a run cannot make, answered before a card asks about them or a tool runs.

Every run of a chat is sent the same tools. What a run of the main chat may do is decided from
its owner while it runs: a prepared graph is compiled before the run has one. What a run that
continues a goal may do is decided by ``GoalRunMiddleware``. A tool that a run, or a subagent of
it, is only told of is ``shown_only``.
"""

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Any, Final

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.messages.tool import ToolCall
from langchain_core.runnables.config import ensure_config, get_async_callback_manager_for_config
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_access import READ_ONLY, denial, read_only
from app.agent_runtime.moldy_proposals import NAME as PROPOSE
from app.agent_runtime.write_failure import NOT_STARTED_NOTICE, WriteFailureText
from app.approvals.moldy_access import DRAFT, reviewed_read
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import current_run_fence
from app.conversation_gate.runtime_ids import new_model_call_id
from app.tools.keys import SKILL_TOOL

NEW_QUESTION: Final = "NEW_QUESTION_REQUIRED"


def _content(reason: str, **outcome: Any) -> str:
    return json.dumps({**outcome, "reason": reason}, ensure_ascii=False)


RESULT_TURN: Final = _content(
    "작업 결과를 알리는 차례라 도구 사용이 막혀 있습니다. 받은 결과로 답하세요.", unavailable=True
)
NO_PROPOSAL: Final = _content(
    "이번 답변에서는 작업을 제안할 수 없습니다. 제안 없이 답하고, 필요하면 새 질문으로 다시 "
    "요청하도록 안내하세요.",
    unavailable=True,
)
NO_DRAFT: Final = _content(
    "이번 답변에서는 글을 저장할 수 없어 저장하지 않았습니다. 저장했다고 말하지 말고 답을 "
    "이어 쓰세요. 저장은 새 질문으로 다시 요청할 수 있습니다.",
    saved=False,
    code=NEW_QUESTION,
)
NO_CHILD_DRAFT: Final = _content(
    "하위 에이전트는 글을 저장할 수 없어 저장하지 않았습니다. 저장할 글을 결과로 돌려주세요.",
    saved=False,
)
NOT_ASKED: Final = _content(
    "사용자가 새로 묻지 않아도 이어지는 차례라 이 도구를 쓸 수 없습니다. 이 도구 없이 이어 가고, "
    "필요하면 새 질문으로 요청하도록 안내하세요.",
    unavailable=True,
)
UNAVAILABLE: Final = _content(NOT_STARTED_NOTICE, unavailable=True)
NO_SCRIPT: Final = _content(
    "이번 답변에서는 스킬의 스크립트를 실행할 수 없어 실행하지 않았습니다. 실행했다고 말하지 말고 "
    "답을 이어 쓰세요. 스크립트는 목표가 없는 대화에서 새 질문으로 요청할 수 있습니다.",
    unavailable=True,
)

NO_CHILD_SCRIPT: Final = _content(
    "하위 에이전트는 스킬의 스크립트를 실행할 수 없어 실행하지 않았습니다. 실행했다고 말하지 말고, "
    "실행할 명령과 준비한 내용을 결과로 돌려주세요.",
    unavailable=True,
)


def _goal_turn(web: str) -> str:
    return (
        "Tool call denied: goal_followup_tool_restricted. 목표를 자동으로 이어 가는 차례라 이 "
        f"호출은 실행하지 않았습니다. 이번 차례에는 도구 목록에 있는 {web}current_datetime, "
        "resolve_relative_date와 이 대화의 파일을 읽고 쓰는 도구만 쓸 수 있습니다. "
        "사용자가 해야 할 일이 남으면 답에 적으세요."
    )


GOAL_TURN: Final = _goal_turn("web_search, web_scraper, ")
GOAL_TURN_OFFLINE: Final = _goal_turn("")
"""For a run that is only told of the web tools."""
_REASONS: Final = frozenset(
    {
        READ_ONLY,
        RESULT_TURN,
        NO_PROPOSAL,
        NO_DRAFT,
        NO_CHILD_DRAFT,
        NOT_ASKED,
        UNAVAILABLE,
        NO_SCRIPT,
        NO_CHILD_SCRIPT,
        GOAL_TURN,
        GOAL_TURN_OFFLINE,
    }
)
_SHOWN_ONLY: Final = "moldy_shown_only"


async def reason_without_contracts(db: AsyncSession, context: OrgContext) -> str | None:
    """Why the main chat's tools are not used where a new question would not use them either."""
    from app.authz.execution_mode import available, enroll_new_chat

    if available(context.tenant_id, context.org_id) and await enroll_new_chat(db, context):
        return None
    return UNAVAILABLE


def shown_only(tool: BaseTool, reason: str | None = None) -> BaseTool:
    """The definition of ``tool`` without what it does: a call only gets the reason. The readers
    of the main chat keep their type, which tells that a chat is one."""
    from app.agent_runtime.moldy_platform import PlatformRead

    told = reason or {PROPOSE: NO_PROPOSAL, DRAFT: NO_DRAFT}.get(tool.name, NOT_ASKED)

    async def answer(**_: Any) -> str:
        raise ToolException(told)

    kind = PlatformRead if isinstance(tool, PlatformRead) else StructuredTool
    return kind(
        name=tool.name,
        description=tool.description,
        args_schema=tool.args_schema or tool.get_input_schema(),
        coroutine=answer,
        handle_tool_error=True,
        metadata={**(tool.metadata or {}), _SHOWN_ONLY: told},
    )


def shown_reason(tool: object) -> str | None:
    """Why the run is only told of ``tool``."""
    return (tool.metadata or {}).get(_SHOWN_ONLY) if isinstance(tool, BaseTool) else None


def without_scripts(tools: Sequence[BaseTool]) -> list[BaseTool]:
    """The tools of a subagent whose run plans each script: only the main agent has a plan, so
    a card for a script of the subagent could not be answered."""
    return [
        shown_only(tool, NO_CHILD_SCRIPT)
        if tool.name == SKILL_TOOL and shown_reason(tool) is None
        else tool
        for tool in tools
    ]


def was_refused(answer: ToolMessage) -> bool:
    return answer.status == "error" and answer.text in _REASONS


def refusal(call: ToolCall, content: str) -> ToolMessage:
    return ToolMessage(
        content,
        id=str(new_model_call_id()),
        name=call["name"],
        tool_call_id=call["id"] or "",
        status="error",
    )


async def refused(
    call: ToolCall, tool: BaseTool | None = None, *, saves: bool = True
) -> ToolMessage | None:
    """The answer to a call that the current run, or this agent of it, cannot make."""
    fence = current_run_fence()
    name = call["name"]
    if fence and fence.result_notice is not None:
        content = RESULT_TURN
    elif reason := shown_reason(tool):
        content = reason
    elif fence is None or not fence.main_tool_owner:
        return None
    elif name == PROPOSE and not fence.main_proposals:
        content = NO_PROPOSAL
    elif name == DRAFT and not saves:
        content = NO_CHILD_DRAFT
    elif name == DRAFT and fence.main_draft is None:
        content = READ_ONLY if await read_only() else NO_DRAFT
    else:
        return None
    return refusal(call, content)


def beyond_reads() -> Callable[[ToolCall, BaseTool | None], Awaitable[ToolMessage | None]]:
    """What answers the calls of one reply that a read-only main chat does not make. The access
    is looked up once, when the reply has such a call."""
    limited: bool | None = None

    async def answer(call: ToolCall, tool: BaseTool | None) -> ToolMessage | None:
        nonlocal limited
        if tool is not None and reviewed_read(tool):
            return None
        if limited is None:
            limited = await read_only()
        return refusal(call, READ_ONLY) if limited else None

    return answer


class _NotStarted(Exception):
    def __str__(self) -> str:
        return WriteFailureText.from_error(NOT_STARTED_NOTICE, "not_started")


async def _show_not_started(answer: ToolMessage) -> None:
    """No tool runs for the call, so nothing else tells the chat how it ended."""
    callbacks = get_async_callback_manager_for_config(ensure_config())
    call = await callbacks.on_tool_start(
        {"name": answer.name}, "", tool_call_id=answer.tool_call_id
    )
    await call.on_tool_error(_NotStarted())


async def answer_refused(
    response: ModelResponse, refuse: Callable[[ToolCall], Awaitable[ToolMessage | None]]
) -> ModelResponse:
    """``response`` with what ``refuse`` answers to the calls that have no answer yet."""
    answered = {
        message.tool_call_id for message in response.result if isinstance(message, ToolMessage)
    }
    answers = [
        answer
        for message in response.result
        if isinstance(message, AIMessage)
        for call in message.tool_calls
        if call["id"] not in answered and (answer := await refuse(call))
    ]
    for answer in answers:
        await _show_not_started(answer)
    return replace(response, result=[*response.result, *answers]) if answers else response


class RefusedCalls(AgentMiddleware):
    """Answers with the model's own message, so approval and connection steps skip the call.

    A subagent is given the main chat's tools, so it has these answers too. One compiled ahead of
    the run never ``saves``: only the main agent holds that right there.
    """

    def __init__(self, *, saves: bool = True) -> None:
        super().__init__()
        self.saves = saves

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        tools = {tool.name: tool for tool in request.tools if isinstance(tool, BaseTool)}
        limited = beyond_reads()

        async def refuse(call: ToolCall) -> ToolMessage | None:
            tool = tools.get(call["name"])
            return await limited(call, tool) or await refused(call, tool, saves=self.saves)

        return await answer_refused(await handler(request), refuse)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """The access may have changed since the reply. A run with an owner is checked again by
        what records its calls."""
        if current_run_fence() is None and (denied := await denial(request)):
            return denied
        return await handler(request)
