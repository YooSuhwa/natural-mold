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

from app.agent_runtime.mcp_auth_context import ARTIFACT_KEY as MCP_AUTH_ARTIFACT
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.recovery_read_tool import RecoverySafeReadTool, before_read_return
from app.agent_runtime.runtime.middleware_slots import place_recovery_boundary
from app.agent_runtime.tools.ask_user import ask_user
from app.agent_runtime.tools.room_question import is_room_question_tool
from app.chat_recovery.fence import RunFence, current_run_fence, lock_run_fence, open_run_session
from app.chat_recovery.identity import recovery_digest
from app.chat_recovery.receipts import (
    AUTH_REJECTED,
    ToolDispatch,
    ToolRecoveryBlocked,
    confirm_dispatch,
    dispatch_scope,
    reserve_dispatch,
)
from app.chat_recovery.review_dispatch import ReviewedDispatch, pending_review
from app.credentials.connection_requirements import runtime_enabled
from app.models.room_work_execution import RoomAssignmentRun
from app.tools.keys import ref_of

_MAX_RESULT_BYTES = 32_768
_READ_RESULT = frozenset({"id", "name", "content", "tool_call_id"})
_REJECTED_RESULT = _READ_RESULT | {"status", "artifact"}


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
    from app.agent_runtime.delegated_child_control import (
        active_child,
        current_delegation_id,
        opens_delegation,
    )

    child = active_child()
    delegation = current_delegation_id() if fence.contract_version else None
    identity = [str(fence.run_id), issuer, tool_key, name, call.get("args")]
    scope = delegation or (child.child_id if child else None)
    if scope:
        identity.extend((str(scope), call_id))
    try:
        digest = recovery_digest(fence.tenant.tenant_id, "tool-arguments", identity)
    except (TypeError, ValueError) as exc:
        raise ToolRecoveryBlocked("tool_receipt_conflict") from exc
    from app.approvals.moldy_access import reviewed_read
    from app.tool_gateway.langchain import GatewayTool
    from app.tools.risk import ToolRiskLevel

    gateway_read = (
        isinstance(request.tool, GatewayTool)
        and request.tool.descriptor.risk.risk_level == ToolRiskLevel.READ_ONLY
    )
    return ToolDispatch(
        call_id,
        name,
        digest,
        isinstance(request.tool, RecoverySafeReadTool) or gateway_read,
        resource_key=tool_key,
        child_id=child.child_id if child else None,
        delegation_id=delegation,
        main_read=bool(
            fence.main_access
            and request.tool
            and request.tool.name == name
            and reviewed_read(request.tool)
        ),
        logical_digest=(
            recovery_digest(fence.tenant.tenant_id, "execution-arguments", identity[1:])
            if fence.contract_version
            else None
        ),
        slot=f"{issuer}:{call_id}" if fence.contract_version else None,
        opens_delegation=opens_delegation(request),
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


def _asks_connection(artifact: object) -> bool:
    """An ``mcp_auth_error`` artifact whose ``interrupt`` asks for a connection, for a
    refusal that shows the call was never sent (``call_unsent``: nothing of the call
    reached the server before it)."""
    auth = artifact.get(MCP_AUTH_ARTIFACT) if isinstance(artifact, Mapping) else None
    if not isinstance(auth, Mapping) or auth.get("call_unsent") is not True:
        return False
    interrupt = auth.get("interrupt")
    return isinstance(interrupt, Mapping) and bool(interrupt)


def _rejected_result(call: ToolDispatch, message: ToolMessage) -> dict[str, Any] | None:
    """The storable auth error result of a write the provider refused (3-7), else ``None``.

    Only an error result that asks for a connection (an MCP auth error, or a built-in
    tool's provider 401 turned into one) proves the provider refused the call; any other
    error may follow an external effect.
    """
    if message.status != "error" or not _asks_connection(message.artifact):
        return None
    if message.tool_call_id != call.call_id or (message.name and message.name != call.tool_name):
        return None
    if message.response_metadata or message.additional_kwargs:
        return None
    if not isinstance(message.content, str) or len(message.content.encode()) > _MAX_RESULT_BYTES:
        return None
    payload = message.model_dump(mode="json", include=set(_REJECTED_RESULT))
    if redact_protocol_data("messages", payload) != payload:
        return None
    return payload


def _replayed(call: ToolDispatch, cached: Mapping[str, Any]) -> ToolMessage:
    """The stored result as the tool's answer: a read's, or a write's auth error result."""
    if (
        set(cached) != (_READ_RESULT if call.read_only else _REJECTED_RESULT)
        or cached.get("tool_call_id") != call.call_id
        or cached.get("name") not in (None, call.tool_name)
        or not isinstance(cached.get("content"), str)
        or (
            not call.read_only
            and (cached.get("status") != "error" or not _asks_connection(cached.get("artifact")))
        )
    ):
        raise ToolRecoveryBlocked("tool_result_unavailable")
    return ToolMessage.model_validate(cached)


async def _confirm(fence: RunFence, call: ToolDispatch, result: ToolMessage | Command) -> None:
    try:
        failed = isinstance(result, ToolMessage) and result.status == "error"
        await confirm_dispatch(
            fence,
            call,
            _stored_result(call, result),
            outcome=("tool_error" if call.read_only else "refused") if failed else "success",
        )
    except GraphBubbleUp:
        raise
    except Exception as exc:
        code = "tool_result_unavailable" if call.read_only else "recovery_effect_unconfirmed"
        raise ToolRecoveryBlocked(code) from exc


async def _reject(fence: RunFence, call: ToolDispatch, result: dict[str, Any]) -> None:
    try:
        await confirm_dispatch(fence, call, result, status=AUTH_REJECTED)
    except GraphBubbleUp:
        raise
    except Exception as exc:
        raise ToolRecoveryBlocked("recovery_effect_unconfirmed") from exc


async def _require_owner(fence: RunFence) -> None:
    from app.chat_recovery.fence import authorize_boundary

    async with open_run_session(fence) as db:
        await authorize_boundary(db, fence, "model")
        await lock_run_fence(db, fence)


class _SavedDispatch(GraphBubbleUp):
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__("stored_tool_result")
        self.result = result


class RecoveryToolMiddleware(AgentMiddleware):
    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        fence = _require_fence()
        await _require_owner(fence)
        if fence.result_notice is not None and fence.main_view is None:
            request = request.override(tools=[], tool_choice=None)
        elif fence.main_view or (fence.main_access and fence.main_tool_owner):
            from app.agent_runtime.moldy_draft_tool import for_model

            projected = for_model(request)
            if isinstance(projected, AIMessage):
                return projected
            request = projected
        elif fence.main_access:
            from app.agent_runtime.moldy_access import limit_model, read_only

            if await read_only():
                request = limit_model(request)
        return await handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        fence = _require_fence()
        if fence.result_notice is not None:
            return ToolMessage(
                name=request.tool_call.get("name"),
                tool_call_id=str(request.tool_call.get("id") or ""),
                status="error",
                content='{"unavailable":true}',
            )
        from app.agent_runtime.moldy_access import denial

        if denied := await denial(request):
            return denied
        from app.agent_runtime import moldy_draft_tool, moldy_proposals

        if type(request.tool) is moldy_draft_tool.DraftTool and not moldy_draft_tool.valid(request):
            return ToolMessage(
                name=moldy_draft_tool.DRAFT,
                tool_call_id=str(request.tool_call.get("id") or ""),
                status="error",
                content='{"saved":false,"code":"ACCESS_CHANGED"}',
            )
        from app.agent_runtime.delegated_child_control import active_child, opens_delegation
        from app.agent_runtime.moldy_platform import PlatformRead, invalid_main_arguments
        from app.agent_runtime.room_peer_tool import RoomPeerTool
        from app.conversation_gate.room_peer_fields import ROOM_PEER_TOOL

        if (
            type(request.tool) is PlatformRead
            and request.tool.name == moldy_proposals.NAME
            and (
                not fence.main_proposals
                or not fence.main_tool_owner
                or active_child()
                or not moldy_proposals.first_choice(request.state, request.tool_call)
            )
        ):
            return ToolMessage(
                name=request.tool.name,
                tool_call_id=request.tool_call["id"],
                status="error",
                content='{"unavailable":true}',
            )
        if (
            type(request.tool) is RoomPeerTool
            and request.tool_call.get("name") == ROOM_PEER_TOOL
            and request.tool.matches(None, None)
        ):
            await _require_owner(fence)
            return await handler(request)
        child = active_child()
        if (
            child
            and child.lifecycle.recovery_pin
            and child.run_id == fence.run_id
            and opens_delegation(request)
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
            if request.tool is ask_user and fence.contract_version == 1:
                await _require_owner(fence)
                return await handler(request)
        call = _dispatch(request, fence)
        if type(request.tool) is PlatformRead and invalid_main_arguments(
            request.tool, call.tool_name, request.tool_call.get("args")
        ):
            await _require_owner(fence)
            return ToolMessage(
                name=call.tool_name,
                tool_call_id=call.call_id,
                status="error",
                content=(
                    '{"error":"invalid_main_arguments","started":false,'
                    '"hint":"This call did not run. Do not repeat it. For drafting or editing, '
                    'write the requested text directly. If information is missing, ask the user."}'
                ),
            )
        from app.team.tools import TeamTool, team_call
        from app.workflows.chat_tool import (
            WorkflowChatTool,
            finished_chat_result,
        )

        if (
            type(request.tool) is WorkflowChatTool
            and fence.chat_resume
            and fence.resume_parent
            and fence.contract_version == 1
            and not child
            and request.tool.name == call.tool_name
        ):
            async with open_run_session(fence) as db:
                await lock_run_fence(db, fence)
                result = await finished_chat_result(
                    db,
                    fence.tenant,
                    request.tool,
                    fence.conversation_id,
                    fence.resume_parent,
                    call.call_id,
                    request.tool_call["args"],
                )
            if result is not None:
                return ToolMessage(name=call.tool_name, tool_call_id=call.call_id, content=result)

        if type(request.tool) is TeamTool:
            if fence.contract_version != 1 or request.tool.name != call.tool_name:
                raise ToolRecoveryBlocked("tool_receipt_conflict")
            from app.team.replay import restore

            if cached_team := await restore(fence, call):
                return cached_team
            if not request.tool.valid_arguments(request.tool_call.get("args")):
                await _require_owner(fence)
                return ToolMessage(
                    name=call.tool_name,
                    tool_call_id=call.call_id,
                    status="error",
                    content=(
                        '{"error":"invalid_team_arguments",'
                        '"hint":"Check the schema and copy the complete original ID exactly."}'
                    ),
                )
            with team_call(call) as invocation:
                await reserve_dispatch(fence, call)
                result = await handler(request)
                if not invocation.stored:
                    raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
                return result
        from app.skills.execution import skill_dispatch

        if skill_dispatch.guarded(fence, call):
            return await skill_dispatch.invoke(fence, call, request, handler)
        from app.conversation_gate.private_inputs import needs_review
        from app.tool_gateway.langchain import GatewayTool

        private = isinstance(request.tool, ReviewedDispatch) and needs_review(
            request.tool_call.get("args", {})
        )
        gateway = isinstance(request.tool, GatewayTool) and not call.read_only and not private
        deferred = private or gateway
        claimed = False

        async def claim_reviewed() -> None:
            nonlocal claimed
            if claimed:
                raise ToolRecoveryBlocked("tool_receipt_conflict")
            saved = await reserve_dispatch(fence, call)
            if saved is not None:
                raise _SavedDispatch(saved)
            claimed = True

        if not deferred:
            cached = await reserve_dispatch(fence, call)
            if cached is not None:
                return _replayed(call, cached)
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
        if denied := await denial(request):
            if not deferred:
                await _confirm(fence, call, denied)
            return denied
        try:
            from app.chat_recovery.review_dispatch import dispatch_refusals
            from app.chat_recovery.search_dispatch import search_dispatch_scope

            with (
                dispatch_scope(call, claim_reviewed if gateway else None),
                before_read_return(record_read if call.read_only else None),
                dispatch_refusals() as refused,
                pending_review(claim_reviewed if private else None),
                search_dispatch_scope(call) as search,
                moldy_draft_tool.dispatched(request, call),
            ):
                response = await handler(request)
                if deferred and not claimed:
                    await claim_reviewed()
        except _SavedDispatch as prior:
            return _replayed(call, prior.result)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            if call.read_only:
                raise
            raise ToolRecoveryBlocked("recovery_effect_unconfirmed") from exc
        if not call.read_only and isinstance(response, ToolMessage) and response.status == "error":
            if response.tool_call_id == call.call_id and (
                (search.rejected and not search.started)
                or (
                    response.name == call.tool_name
                    and response.tool_call_id == call.call_id
                    and any(item is response for item in refused)
                )
            ):
                await _confirm(fence, call, response)
                return response
            rejected = _rejected_result(call, response) if runtime_enabled() else None
            if rejected is None:
                raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
            await _reject(fence, call, rejected)
            return response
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
