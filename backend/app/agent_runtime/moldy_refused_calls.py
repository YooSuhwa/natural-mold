"""Calls a main run cannot make, answered before a card asks about them or a tool runs.

Every run of the main chat is sent the same tools, so what a run may do is decided from its
owner while it runs: a prepared graph is compiled before the run has one.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, Final

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.messages.tool import ToolCall
from langchain_core.runnables.config import ensure_config, get_async_callback_manager_for_config

from app.agent_runtime.moldy_access import READ_ONLY, read_only
from app.agent_runtime.moldy_proposals import NAME as PROPOSE
from app.agent_runtime.write_failure import NOT_STARTED_NOTICE, WriteFailureText
from app.approvals.moldy_access import DRAFT
from app.chat_recovery.fence import current_run_fence
from app.conversation_gate.runtime_ids import new_model_call_id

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
_REASONS: Final = frozenset({READ_ONLY, RESULT_TURN, NO_PROPOSAL, NO_DRAFT, NO_CHILD_DRAFT})


def was_refused(answer: ToolMessage) -> bool:
    return answer.status == "error" and answer.text in _REASONS


async def refused(call: ToolCall, *, saves: bool = True) -> ToolMessage | None:
    """The answer to a call that the current run, or this agent of it, cannot make."""
    fence = current_run_fence()
    if fence is None:
        return None
    name = call["name"]
    if fence.result_notice is not None:
        content = RESULT_TURN
    elif not fence.main_tool_owner:
        return None
    elif name == PROPOSE and not fence.main_proposals:
        content = NO_PROPOSAL
    elif name == DRAFT and not saves:
        content = NO_CHILD_DRAFT
    elif name == DRAFT and fence.main_draft is None:
        content = READ_ONLY if await read_only() else NO_DRAFT
    else:
        return None
    return ToolMessage(
        content,
        id=str(new_model_call_id()),
        name=name,
        tool_call_id=call["id"] or "",
        status="error",
    )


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
        response = await handler(request)
        answers = [
            answer
            for message in response.result
            if isinstance(message, AIMessage)
            for call in message.tool_calls
            if (answer := await refused(call, saves=self.saves))
        ]
        for answer in answers:
            await _show_not_started(answer)
        return replace(response, result=[*response.result, *answers]) if answers else response
