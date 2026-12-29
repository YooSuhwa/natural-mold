"""A subagent that could not finish answers its parent instead of ending the whole run.

Only failures that belong to that one subagent are answered: its model or an outside service
failed, it reached a call limit, or it went round in circles. Everything that is about the
run itself still ends it: a stop or an approval, a revoked permission, a spend limit, a sign-in
the user has to renew, a write whose outcome is unknown, and any error nobody classified.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Final

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp

from app.agent_runtime.run_error_codes import (
    CALL_LIMIT_REACHED,
    CONNECTION_RUN_CODES,
    run_error_code,
)
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.runtime.repeated_steps import RepeatedStepsError
from app.agent_runtime.stream_error_messages import public_stream_error_message
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.chat_recovery.review_dispatch import settled_failure
from app.tools.keys import DELEGATION_TOOL

CONTAINED: Final = CONNECTION_RUN_CODES | {
    CALL_LIMIT_REACHED,
    OutputLimitError.code,
    PartialModelStreamError.code,
    RepeatedStepsError.code,
}
_ADVICE: Final = (
    "이 하위 에이전트가 실패하기 전에 실행한 작업은 그대로 남아 있을 수 있습니다. 같은 일을 다시 "
    "맡기기 전에 이미 처리된 내용이 있는지 확인하세요. 다시 맡겨도 실패하면 다른 방법으로 "
    "처리하거나, 이 부분을 끝내지 못했다고 사용자에게 알리세요."
)


def child_failure(error: BaseException, call_id: str) -> ToolMessage | None:
    """The answer for a failure of one subagent; ``None`` when the run has to end."""
    if isinstance(error, GraphBubbleUp) or not isinstance(error, Exception):
        return None
    if run_error_code(error, "") not in CONTAINED:
        return None
    text = (
        f"하위 에이전트가 일을 끝내지 못했습니다. {public_stream_error_message(error)}\n{_ADVICE}"
    )
    return settled_failure(
        ToolMessage(text, name=DELEGATION_TOOL, tool_call_id=call_id, status="error")
    )


class ChildFailureResult(AgentMiddleware[Any, Any, Any]):
    """The innermost wrapper of ``task`` where Deep Agents runs the subagent itself."""

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[Any]]
    ) -> Any:
        if request.tool_call.get("name") != DELEGATION_TOOL:
            return await handler(request)
        try:
            return await handler(request)
        except Exception as error:
            answer = child_failure(error, str(request.tool_call.get("id") or ""))
            if answer is None:
                raise
            return answer
