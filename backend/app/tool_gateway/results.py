from __future__ import annotations

from typing import Any

from langchain_core.messages import ToolMessage

from app.agent_runtime.tool_failures import stop_if_unconfirmed
from app.chat_recovery.review_dispatch import settled_failure
from app.tool_gateway.contracts import ToolResult

_REFUSED = {
    "approval_required": "이 도구는 실행하기 전에 사용자의 승인이 필요합니다.",
    "approval_unavailable": "이번 호출에 쓸 수 있는 승인이 없습니다. 다시 요청해 주세요.",
    "scheduled_approval_required": "관리자가 이 도구를 미리 허용해야 예약 실행에서 쓸 수 있습니다.",
    "tool_rate_limited": "이 도구의 분당 호출 한도에 도달했습니다. 다음 분에 다시 시도해 주세요.",
    "emergency_stop": "긴급 중지 상태라서 요청을 보내지 않았습니다.",
    "tool_blocked": "이 도구를 사용할 권한이 없어 요청을 보내지 않았습니다.",
    "tool_disabled": "삭제되거나 꺼진 도구라서 요청을 보내지 않았습니다.",
    "registration_not_approved": "아직 승인되지 않은 도구라서 요청을 보내지 않았습니다.",
    "availability_unknown": "도구를 쓸 수 있는지 확인하지 못해 요청을 보내지 않았습니다.",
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
    if result.outcome == "unknown":
        stop_if_unconfirmed()
    if call_id is None:
        return result.content
    message = ToolMessage(
        result.content, tool_call_id=call_id, name=name, artifact=result.artifact, status="error"
    )
    if isinstance(result.artifact, dict) and "mcp_auth_error" in result.artifact:
        return message
    return settled_failure(message)
