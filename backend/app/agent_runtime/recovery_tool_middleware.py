"""Fence model and tool dispatch on ordinary chat graphs eligible for worker recovery."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ToolCallRequest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command
from sqlalchemy import select

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.recovery_read_tool import RecoverySafeReadTool, before_read_return
from app.agent_runtime.runtime.middleware_slots import place_recovery_boundary
from app.agent_runtime.tools.ask_user import ask_user
from app.agent_runtime.tools.room_question import is_room_question_tool
from app.chat_recovery.fence import RunFence, current_run_fence, lock_run_fence, open_run_session
from app.chat_recovery.identity import recovery_digest
from app.chat_recovery.receipts import (
    ToolDispatch,
    ToolRecoveryBlocked,
    confirm_dispatch,
    reserve_dispatch,
)
from app.models.room_work_execution import RoomAssignmentRun
from app.tools.keys import ref_of

_MAX_RESULT_BYTES = 32_768


def _require_fence() -> RunFence:
    fence = current_run_fence()
    if fence is None:
        raise ToolRecoveryBlocked("tool_receipt_conflict")
    return fence


def _dispatch(request: ToolCallRequest, fence: RunFence) -> ToolDispatch:
    call = request.tool_call
    call_id, name = call.get("id"), call.get("name")
    if not call_id or not name or len(call_id) > 255 or len(name) > 255:
        raise ToolRecoveryBlocked("tool_receipt_conflict")
    messages = request.state.get("messages", ()) if isinstance(request.state, Mapping) else ()
    issuer = next((m.id for m in reversed(messages) if isinstance(m, AIMessage)), None)
    tool_key = ref_of(request.tool).key if request.tool is not None else None
    from app.agent_runtime.delegated_child_control import active_child

    child = active_child()
    identity = [str(fence.run_id), issuer, tool_key, name, call.get("args")]
    if child:
        identity.extend((str(child.child_id), call_id))
    try:
        digest = recovery_digest(fence.tenant.tenant_id, "tool-arguments", identity)
    except (TypeError, ValueError) as exc:
        raise ToolRecoveryBlocked("tool_receipt_conflict") from exc
    return ToolDispatch(
        call_id,
        name,
        digest,
        isinstance(request.tool, RecoverySafeReadTool),
        child_id=child.child_id if child else None,
    )


def _stored_result(call: ToolDispatch, message: ToolMessage | Command) -> dict[str, Any] | None:
    if not call.read_only or not isinstance(message, ToolMessage) or message.status != "success":
        return None
    if message.tool_call_id != call.call_id or (message.name and message.name != call.tool_name):
        return None
    if message.artifact is not None or message.response_metadata or message.additional_kwargs:
        return None
    if not isinstance(message.content, str) or len(message.content.encode()) > _MAX_RESULT_BYTES:
        return None
    payload = message.model_dump(mode="json", include={"id", "name", "content", "tool_call_id"})
    if redact_protocol_data("messages", payload) != payload:
        return None
    return payload


async def _confirm(fence: RunFence, call: ToolDispatch, result: ToolMessage | Command) -> None:
    try:
        await confirm_dispatch(fence, call, _stored_result(call, result))
    except GraphBubbleUp:
        raise
    except Exception as exc:
        code = "tool_result_unavailable" if call.read_only else "recovery_effect_unconfirmed"
        raise ToolRecoveryBlocked(code) from exc


async def _require_owner(fence: RunFence) -> None:
    async with open_run_session(fence) as db:
        await lock_run_fence(db, fence)


class RecoveryToolMiddleware(AgentMiddleware):
    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        await _require_owner(_require_fence())
        return await handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        fence = _require_fence()
        from app.agent_runtime.delegated_child_control import active_child
        from app.agent_runtime.room_peer_tool import RoomPeerTool
        from app.conversation_gate.room_peer_fields import ROOM_PEER_TOOL

        if (
            type(request.tool) is RoomPeerTool
            and request.tool_call.get("name") == ROOM_PEER_TOOL
            and request.tool.matches(None, None)
        ):
            await _require_owner(fence)
            return await handler(request)
        # Only the outer dispatch already admitted by DelegatedTaskDispatch
        # is orchestration. Tools inside that child still need individual receipts.
        child = active_child()
        if (
            child
            and child.lifecycle.recovery_pin
            and child.run_id == fence.run_id
            and request.tool_call.get("name") == "task"
            and request.tool_call.get("id") == child.tool_call_id
            and request.runtime is not None
            and (request.runtime.config.get("configurable") or {}).get("checkpoint_ns")
            == child.namespace
        ):
            await _require_owner(fence)
            return await handler(request)
        native_question = is_room_question_tool(request.tool)
        if (request.tool is ask_user or native_question) and request.tool_call.get(
            "name"
        ) == ask_user.name:
            async with open_run_session(fence) as db:
                run = await lock_run_fence(db, fence)
                room_run = await db.scalar(
                    select(RoomAssignmentRun.run_id).where(
                        RoomAssignmentRun.run_id == fence.run_id,
                        RoomAssignmentRun.conversation_id == fence.conversation_id,
                    )
                )
                if native_question:
                    from app.conversation_gate.room_question_fields import (
                        room_question_runtime_enabled,
                    )
                    from app.conversation_runs.room_controls import (
                        ROOM_CONTROL_METADATA_KEY,
                        supports_room_controls,
                    )
                    from app.guardrails.pinning import admission_policy_for_run

                    metadata = run.metadata_json or {}
                    if (
                        room_run is None
                        or not supports_room_controls(metadata.get(ROOM_CONTROL_METADATA_KEY))
                        or not room_question_runtime_enabled(
                            admission_policy_for_run(metadata, fence.tenant.tenant_id)
                        )
                    ):
                        raise ToolRecoveryBlocked("tool_receipt_conflict")
            if room_run is not None:
                return await handler(request)
        call = _dispatch(request, fence)
        cached = await reserve_dispatch(fence, call)
        if cached is not None:
            if (
                set(cached) != {"id", "name", "content", "tool_call_id"}
                or cached.get("tool_call_id") != call.call_id
                or cached.get("name") not in (None, call.tool_name)
                or not isinstance(cached.get("content"), str)
            ):
                raise ToolRecoveryBlocked("tool_result_unavailable")
            return ToolMessage.model_validate(cached)
        recorded = False

        async def record_read(name: str, value: Any) -> None:
            nonlocal recorded
            if name != call.tool_name or not isinstance(value, str):
                raise ToolRecoveryBlocked("tool_result_unavailable")
            await _confirm(
                fence, call, ToolMessage(name=name, tool_call_id=call.call_id, content=value)
            )
            recorded = True

        await _require_owner(fence)
        try:
            with before_read_return(record_read if call.read_only else None):
                response = await handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            if call.read_only:
                raise
            raise ToolRecoveryBlocked("recovery_effect_unconfirmed") from exc
        if not call.read_only and isinstance(response, ToolMessage) and response.status == "error":
            raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
        if not recorded:
            await _confirm(fence, call, response)
        return response


def with_recovery_fence(
    middleware: list[Any], children: list[dict[str, Any]]
) -> tuple[list[Any], list[dict[str, Any]]]:
    if current_run_fence() is None:
        return middleware, children
    guarded = []
    for spec in children:
        if "runnable" in spec or "graph_id" in spec:
            guarded.append(spec)
        else:
            stack: Sequence[Any] = spec.get("middleware") or ()
            guarded.append(
                {**spec, "middleware": place_recovery_boundary(stack, RecoveryToolMiddleware())}
            )
    return place_recovery_boundary(middleware, RecoveryToolMiddleware()), guarded
