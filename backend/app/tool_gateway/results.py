from __future__ import annotations

from typing import Any

from langchain_core.messages import ToolMessage

from app.agent_runtime.tool_failures import stop_if_unconfirmed
from app.chat_recovery.review_dispatch import settled_failure
from app.tool_gateway.contracts import ToolResult

_REFUSED = {
    "tool_name_ambiguous": "같은 이름을 쓰는 도구가 여럿입니다. 새 이름을 확인해 주세요.",
    "invalid_arguments": "도구에 전달할 값을 확인해 주세요. 요청을 보내지 않았습니다.",
    "definition_changed": "도구 정보가 바뀌었습니다. 도구를 다시 확인해 주세요.",
    "connection_required": "도구를 사용하려면 계정을 연결해 주세요.",
}


def refused(reason: str, content: str | None = None) -> ToolResult:
    return ToolResult(
        "refused",
        content or _REFUSED.get(reason, "이 도구를 사용할 수 없어 요청을 보내지 않았습니다."),
        reason=reason,
    )


def failure_message(result: ToolResult, name: str, call_id: str | None) -> Any:
    if result.may_have_run or result.outcome == "unknown":
        stop_if_unconfirmed()
    if call_id is None:
        return result.content
    message = ToolMessage(
        result.content, tool_call_id=call_id, name=name, artifact=result.artifact, status="error"
    )
    if isinstance(result.artifact, dict) and "mcp_auth_error" in result.artifact:
        return message
    return settled_failure(message)
