from langchain.agents.middleware.types import ModelRequest, ToolCallRequest
from langchain_core.messages import SystemMessage, ToolMessage
from langchain_core.tools import BaseTool

from app.approvals.moldy_access import observe, reviewed_read
from app.chat_recovery.fence import (
    current_main_view,
    current_run_fence,
    lock_run_fence,
    open_run_session,
)

READ_ONLY = '{"code":"ACCESS_READ_ONLY","executed":false}'
READ_RULE = (
    "읽기 전용 대화입니다. 대화로 직접 답하고 제공된 내부 조회만 사용하세요. "
    "글쓰기와 문장 수정은 도구 없이 질문과 같은 언어로 글을 완성하세요. "
    "파일 생성, 실행, 발송, 외부 조회, 위임, 기억 저장과 연결 변경은 할 수 없습니다. "
    "실행했다고 말하지 말고 변경이 필요하면 사용자가 기본 액세스로 전환하도록 안내하세요."
)


async def read_only() -> bool:
    view = current_main_view()
    if not view or not view.main_access:
        return False
    from app.chat_recovery.fence import main_read_only, view_read_only

    if (fence := current_run_fence()) is None or fence.contract_version is None:
        return await view_read_only(view)
    async with open_run_session(fence) as db:
        run = await lock_run_fence(db, fence)
        return await main_read_only(db, fence, run)


def limit_model(request: ModelRequest) -> ModelRequest:
    visible = [t for t in request.tools if isinstance(t, BaseTool) and reviewed_read(t)]
    system = request.system_message
    content = system.content if system else ""
    guidance = (
        content + "\n\n" + READ_RULE
        if isinstance(content, str)
        else [*content, {"type": "text", "text": READ_RULE}]
    )
    return request.override(
        tools=[*visible],
        tool_choice=None,
        system_message=system.model_copy(update={"content": guidance})
        if system
        else SystemMessage(content=guidance),
    )


async def denial(request: ToolCallRequest) -> ToolMessage | None:
    view = current_main_view()
    if not view or not view.main_access:
        return None
    tool = request.tool
    call = request.tool_call
    if tool and tool.name == call.get("name") and reviewed_read(tool):
        return None
    if not await read_only():
        return None
    observe("denied", "read_only")
    return ToolMessage(
        name=call.get("name"),
        tool_call_id=str(call.get("id") or ""),
        status="error",
        content=READ_ONLY,
    )
