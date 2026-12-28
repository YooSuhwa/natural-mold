"""One transport implementation for agent and prepared MCP dispatch.

MCP 401/403 responses are typed (``McpAuthError``, F-12): they are never retried
and come back as an error ToolMessage with an ``mcp_auth_error`` artifact (see
``mcp_auth_context``). An error that the server answered and a timeout are not
retried either. Every failure is an error result (``tool_failures``). A write that was sent and
got no answer may have run: the result says so, and a fenced call, which has a single dispatch
receipt, stops the chat.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

import httpx
import httpx2
from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import ensure_config
from langchain_core.tools import BaseTool
from langgraph.constants import TAG_NOSTREAM
from langgraph.errors import GraphBubbleUp
from pydantic import PrivateAttr

from app.agent_runtime.mcp_auth_context import McpAuthContext, auth_error_result
from app.agent_runtime.mcp_auth_errors import McpAuthError, classify_mcp_error
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.run_error_codes import (
    ADDRESS_UNKNOWN,
    SERVICE_DISCONNECTED,
    SERVICE_TIMEOUT,
    connection_error_code,
)
from app.agent_runtime.tool_failures import (
    MAY_HAVE_RUN,
    ToolCallFailed,
    failed_result,
    stop_if_unconfirmed,
)
from app.agent_runtime.write_failure import WriteFailure
from app.chat_recovery.review_dispatch import ReviewedDispatch, before_transport
from app.mcp import decisions
from app.mcp.apps import sanitize_result_meta, sanitize_result_payload
from app.mcp.decisions import DecisionContext
from app.mcp.domain import McpAppRuntimeContext
from app.mcp.gateway import GatewayUnavailable
from app.mcp.sdk import (
    RESULT_ENVELOPE,
    CallProgress,
    GatewayRefused,
    RelayRefused,
    ServerRefusal,
    ToolAnsweredError,
    ToolMissingError,
    call_progress,
    connection_closed,
)
from app.outbound.destination import OutboundBlockedError
from app.schemas.mcp_apps import McpAppArtifact
from app.tool_gateway.contracts import Outcome, PreparedCall, ToolCallContext, ToolResult
from app.tool_gateway.executors.mcp_connection import active_run_id

logger = logging.getLogger(__name__)

_MCP_RESULT_ENVELOPE = RESULT_ENVELOPE
_ACTIVE_TOOL_CALL_ID: ContextVar[str | None] = ContextVar("moldy_mcp_tool_call_id", default=None)
BindingRecorder = Callable[
    [
        McpAppRuntimeContext,
        str,
        str,
        dict[str, Any] | None,
        dict[str, Any] | None,
    ],
    Awaitable[str | None],
]


class McpDispatchFailure(ToolCallFailed):
    def __init__(
        self,
        message: str,
        *,
        outcome: Outcome = "refused",
        reason: str | None = None,
        may_have_run: bool = False,
        write_failure: WriteFailure | None = None,
    ) -> None:
        super().__init__(message)
        self.write_failure = write_failure
        self.outcome: Outcome = outcome
        self.reason = reason
        self.may_have_run = may_have_run


def unreached(error: BaseException) -> str | None:
    """How a tool result names a server that kept silent or could not be connected to.

    A connection lost later is named apart, because the server may have run the call. The
    chat screen reads these words (``mcpToolFailure`` in ``tool-result-status.ts``).
    """
    if isinstance(error, RelayRefused):
        return str(error)
    code = connection_error_code(error)
    if isinstance(error, TimeoutError) or code == SERVICE_TIMEOUT:
        return "no answer from the server"
    if connection_closed(error) or (code == SERVICE_DISCONNECTED and not _never_connected(error)):
        return "the connection to the server was lost before it answered"
    if code in (SERVICE_DISCONNECTED, ADDRESS_UNKNOWN):
        return "the connection to the server failed"
    return None


def _never_connected(error: BaseException | None) -> bool:
    while error is not None:
        if isinstance(error, (httpx.ConnectError, httpx2.ConnectError)):
            return True
        error = error.__cause__
    return False


class MCPToolWithRetry(ReviewedDispatch, BaseTool):
    """Wrap a LangChain MCP tool with bounded retry and timeout behavior."""

    _original_tool: BaseTool = PrivateAttr()
    _max_retries: int = PrivateAttr()
    _retry_delay: float = PrivateAttr()
    _timeout_seconds: float = PrivateAttr()
    _mcp_app_context: McpAppRuntimeContext | None = PrivateAttr(default=None)
    _binding_recorder: BindingRecorder | None = PrivateAttr(default=None)
    _auth_context: McpAuthContext | None = PrivateAttr(default=None)
    _decision_context: DecisionContext | None = PrivateAttr(default=None)
    _read_only: bool = PrivateAttr(default=False)

    def __init__(
        self,
        original_tool: BaseTool,
        *,
        max_retries: int = 2,
        retry_delay: float = 0.25,
        timeout_seconds: float = 30.0,
        mcp_app_context: McpAppRuntimeContext | None = None,
        binding_recorder: BindingRecorder | None = None,
        auth_context: McpAuthContext | None = None,
        decision_context: DecisionContext | None = None,
        read_only: bool = False,
    ) -> None:
        super().__init__(
            name=original_tool.name,
            description=original_tool.description or "",
            args_schema=original_tool.args_schema,
            return_direct=original_tool.return_direct,
            metadata=getattr(original_tool, "metadata", None),
            response_format=original_tool.response_format,
        )
        self._original_tool = original_tool
        self._max_retries = 1 if mcp_app_context is not None else max(1, max_retries)
        self._retry_delay = max(0.0, retry_delay)
        self._timeout_seconds = max(0.1, timeout_seconds)
        self._mcp_app_context = mcp_app_context
        self._binding_recorder = binding_recorder
        self._auth_context = auth_context
        self._decision_context = decision_context
        self._read_only = read_only

    async def ainvoke(
        self,
        input: Any,
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> Any:
        """Capture the actual ToolCall id before BaseTool parses its arguments."""

        tool_call_id = input.get("id") if isinstance(input, dict) else None
        configurable = (config or {}).get("configurable", {})
        run_id = configurable.get("moldy_run_id") if isinstance(configurable, dict) else None
        call_token = _ACTIVE_TOOL_CALL_ID.set(
            tool_call_id if isinstance(tool_call_id, str) else None
        )
        run_token = active_run_id.set(run_id if isinstance(run_id, str) else None)
        try:
            return await super().ainvoke(input, config=config, **kwargs)
        except McpAuthError as error:
            content, artifact = await auth_error_result(
                error, self._auth_context, self.name, run_id=active_run_id.get()
            )
            if not isinstance(tool_call_id, str):
                return content
            return ToolMessage(
                content,
                artifact=artifact,
                tool_call_id=tool_call_id,
                name=self.name,
                status="error",
            )
        except ToolCallFailed as error:
            return failed_result(error, input, self.name)
        finally:
            active_run_id.reset(run_token)
            _ACTIVE_TOOL_CALL_ID.reset(call_token)

    async def _server_stopped(self) -> bool:
        context = self._decision_context
        if context is None or not context.server_id:
            return False
        from app.approvals.emergency import server_stopped

        try:
            return await server_stopped(context.tenant_id, uuid.UUID(context.server_id))
        except Exception:
            logger.warning("emergency stop check failed for MCP server %s", context.server_id)
            return True

    async def _refused(self) -> str | None:
        """Switched off, no longer registered or blocked for this person (plan 3.11)."""
        context = self._decision_context
        if context is None or not context.tool_id:
            return None
        from app.authz import tool_blocks

        try:
            return await tool_blocks.call_refusal(
                context.tenant_id, context.org_id, context.user_id, uuid.UUID(context.tool_id)
            )
        except Exception:
            logger.warning("tool availability check failed for MCP tool %s", context.tool_id)
            return "availability_unknown"

    async def _arun(
        self,
        *args: Any,
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> Any:
        payload = kwargs if kwargs else (args[0] if args and isinstance(args[0], dict) else {})
        return await self._send(payload, config, None)

    async def dispatch(
        self, ctx: ToolCallContext, call: PreparedCall, *, deadline: float
    ) -> ToolResult:
        call_token = _ACTIVE_TOOL_CALL_ID.set(call.call_id)
        run_token = active_run_id.set(ctx.run_id)
        try:
            value = await self._send(dict(call.arguments), ctx.config, deadline)
            if self.response_format == "content_and_artifact":
                return ToolResult("success", *value)
            return ToolResult("success", value)
        except McpAuthError as error:
            content, artifact = await auth_error_result(
                error, self._auth_context, self.name, run_id=ctx.run_id
            )
            return ToolResult("refused", content, artifact, reason="mcp_auth_required")
        except McpDispatchFailure as error:
            return ToolResult(
                error.outcome,
                str(error),
                may_have_run=error.may_have_run,
                write_failure=error.write_failure,
                reason=error.reason,
            )
        finally:
            active_run_id.reset(run_token)
            _ACTIVE_TOOL_CALL_ID.reset(call_token)

    async def _send(
        self, payload: dict[str, Any], config: RunnableConfig | None, deadline: float | None
    ) -> Any:
        last_error: BaseException | None = None

        async def decided(
            outcome: decisions.Outcome,
            reason: str | None,
            attempts: int,
            may_have_run: bool = False,
        ) -> None:
            await decisions.record(
                self._decision_context,
                outcome=outcome,
                reason_code=reason,
                arguments=payload,
                attempts=attempts,
                run_id=active_run_id.get(),
                may_have_run=may_have_run,
            )

        if await self._server_stopped():
            await decided("denied", "emergency_stop", 0)
            raise McpDispatchFailure(
                f"[MCP Tool Error] {self.name}: this MCP server is emergency-stopped"
            )
        refusal = await self._refused()
        if refusal is not None:
            await decided("denied", refusal, 0)
            raise McpDispatchFailure(
                f"[MCP Tool Error] {self.name}: this tool is not available to you now"
            )
        from app.conversation_gate.private_inputs import (
            authorize_arguments,
            contact_query,
            contact_scope,
            masked_contact,
            needs_review,
        )

        query: str | dict[str, str] | None = None
        name = self._original_tool.name
        numbered = needs_review(payload)
        if numbered or masked_contact(name, payload):
            context = self._decision_context
            auth = self._auth_context
            if (
                not context
                or not auth
                or not context.server_id
                or not context.tool_id
                or context.tool_name != name
                or auth.server_id != context.server_id
            ):
                message = "Contact destination unavailable."
            else:
                from urllib.parse import urlsplit

                host = urlsplit(auth.server_url).hostname
                source = f"{auth.server_name} ({host})" if host else auth.server_name
                identity = [
                    context.server_id,
                    context.tool_id,
                    context.reviewed_fingerprint,
                    auth.server_url,
                    auth.credential_id,
                ]
                if numbered:
                    query = await authorize_arguments(f"{source} · {name}", identity, payload)
                    message = "Private tool call cancelled."
                else:
                    query = await contact_query(name, source, identity, payload)
                    message = "Contact search cancelled."
            if not query:
                await decided("denied", "contact_not_confirmed", 0)
                raise McpDispatchFailure(message)
        from app.chat_recovery.fence import current_run_fence

        attempts = 1 if query or current_run_fence() is not None else self._max_retries
        progress = CallProgress()
        for attempt in range(attempts):
            if self._decision_context and self._decision_context.moldy_connection is not None:
                from app.authz.moldy_links import permits_dispatch

                if not await permits_dispatch(self._decision_context):
                    await decided("denied", "link_revoked", attempt)
                    raise McpDispatchFailure(
                        f"[MCP Tool Error] {self.name}: this tool is not available to you now"
                    )
            if attempt == 0:
                await before_transport()
            try:
                original_input: Any = payload
                if self.response_format == "content_and_artifact":
                    original_input = {
                        "name": self._original_tool.name,
                        "args": payload,
                        "id": "mcp-retry-internal",
                        "type": "tool_call",
                    }
                with contact_scope(name, query), call_progress() as progress:
                    transport = ensure_config(config)
                    transport["tags"] = [*transport.get("tags", []), TAG_NOSTREAM]
                    result = await asyncio.wait_for(
                        self._original_tool.ainvoke(original_input, config=transport),
                        timeout=(
                            self._timeout_seconds
                            if deadline is None
                            else max(0.0, deadline - asyncio.get_running_loop().time())
                        ),
                    )
                if self.response_format == "content_and_artifact" and isinstance(
                    result, ToolMessage
                ):
                    artifact, result_meta = _unwrap_mcp_result_artifact(result.artifact)
                    app_artifact = await self._mcp_app_artifact(
                        result_meta=result_meta,
                        structured_content=(
                            artifact.get("structured_content")
                            if isinstance(artifact, dict)
                            and isinstance(artifact.get("structured_content"), dict)
                            else None
                        ),
                    )
                    if app_artifact is not None:
                        artifact = {**(artifact or {}), "mcp_app": app_artifact}
                    await decided("success", None, attempt + 1)
                    return result.content, artifact
                await decided("success", None, attempt + 1)
                return result
            except GraphBubbleUp:
                raise
            except (GatewayUnavailable, OutboundBlockedError):
                await decided("denied", "mcp_destination_unavailable", 0)
                raise McpDispatchFailure(
                    f"[MCP Tool Error] {self.name}: the connection to the server failed. "
                    "This tool is temporarily unavailable and the call was not sent.",
                    reason="mcp_destination_unavailable",
                ) from None
            except GatewayRefused as refused:
                await decided("denied", "mcp_gateway_refused", attempt + 1)
                raise McpDispatchFailure(f"[MCP Tool Error] {self.name}: {refused}") from None
            except Exception as exc:
                auth_error = classify_mcp_error(exc)
                if auth_error is not None:
                    await decided("denied", "mcp_auth_required", attempt + 1)
                    auth_error.call_unsent = auth_error.call_unsent and attempt == 0
                    raise auth_error from None
                last_error = exc
                if isinstance(exc, ToolAnsweredError | TimeoutError):
                    attempts = attempt + 1
                    break
                if attempt + 1 < attempts and self._retry_delay > 0:
                    await asyncio.sleep(self._retry_delay)
        assert last_error is not None  # noqa: S101 — retry-loop invariant (type narrowing)
        http_status = (
            last_error.response.status_code if isinstance(last_error, ServerRefusal) else None
        )
        may_have_run = not (
            self._read_only or progress.never_sent or isinstance(last_error, ToolAnsweredError)
        ) and (http_status is None or http_status == 408 or http_status >= 500)
        await decided("failure", f"mcp_error:{type(last_error).__name__}", attempts, may_have_run)
        if may_have_run and http_status is None:
            stop_if_unconfirmed()
        if http_status is not None:
            detail = f"MCP server answered HTTP {http_status}"
        elif isinstance(last_error, ToolAnsweredError):
            detail = str(last_error)
        elif isinstance(last_error, TimeoutError):
            detail = f"no answer within {self._timeout_seconds:g} seconds"
        else:
            detail = unreached(last_error) or type(last_error).__name__
        write_failure: WriteFailure | None = None
        if may_have_run:
            detail = f"{detail}. {MAY_HAVE_RUN}"
            code = connection_error_code(last_error)
            if http_status is not None:
                write_failure = "unconfirmed"
            elif isinstance(last_error, TimeoutError) or code == SERVICE_TIMEOUT:
                write_failure = "timeout"
            elif connection_closed(last_error) or code == SERVICE_DISCONNECTED:
                write_failure = "disconnected"
            else:
                write_failure = "unconfirmed"
        outcome: Outcome
        if http_status is not None or isinstance(last_error, ToolAnsweredError):
            outcome = "tool_error"
        elif may_have_run:
            outcome = "unknown"
        elif progress.never_sent:
            outcome = "refused"
            detail = (
                "the connection to the server failed" if unreached(last_error) is None else detail
            )
            detail += ". This tool is temporarily unavailable and the call was not sent."
        elif isinstance(last_error, TimeoutError):
            outcome = "timeout"
        else:
            outcome = "tool_error"
        reason = "mcp_tool_missing" if isinstance(last_error, ToolMissingError) else None
        raise McpDispatchFailure(
            f"[MCP Tool Error] {self.name}: {detail}",
            outcome=outcome,
            reason=reason,
            may_have_run=may_have_run,
            write_failure=write_failure,
        )

    async def _mcp_app_artifact(
        self,
        *,
        result_meta: dict[str, Any] | None,
        structured_content: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        context = self._mcp_app_context
        recorder = self._binding_recorder
        tool_call_id = _ACTIVE_TOOL_CALL_ID.get()
        run_id = active_run_id.get()
        if (
            context is None
            or recorder is None
            or not isinstance(tool_call_id, str)
            or not isinstance(run_id, str)
        ):
            return None
        redacted_meta = redact_protocol_data(
            "tools/call",
            result_meta,
            redact_memory=False,
        )
        safe_result_meta = redacted_meta if isinstance(redacted_meta, dict) else None
        bounded_structured = sanitize_result_payload(structured_content)
        if structured_content is not None and not isinstance(bounded_structured, dict):
            return None
        redacted_structured = redact_protocol_data(
            "tools/call",
            bounded_structured,
            redact_memory=False,
        )
        safe_structured = redacted_structured if isinstance(redacted_structured, dict) else None
        try:
            binding_id = await recorder(
                context,
                run_id,
                tool_call_id,
                safe_result_meta,
                safe_structured,
            )
        except Exception:
            logger.warning("MCP App provenance write failed", exc_info=True)
            return None
        if binding_id is None:
            return None
        try:
            artifact = McpAppArtifact.model_validate(
                {
                    "binding_id": binding_id,
                    "run_id": run_id,
                    "resource_uri": context.resource_uri,
                    "tool_meta": context.tool_meta,
                    "result_meta": safe_result_meta,
                }
            )
        except ValueError:
            logger.warning("MCP App provenance recorder returned an invalid binding reference")
            return None
        return artifact.model_dump(mode="json", exclude_none=True)

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        return asyncio.run(self._arun(*args, **kwargs))


def _unwrap_mcp_result_artifact(
    artifact: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(artifact, dict):
        return None, None
    structured = artifact.get("structured_content")
    if not isinstance(structured, dict) or _MCP_RESULT_ENVELOPE not in structured:
        return artifact, None
    envelope = structured.get(_MCP_RESULT_ENVELOPE)
    if not isinstance(envelope, dict):
        return None, None
    original = envelope.get("structured_content")
    restored = {"structured_content": original} if isinstance(original, dict) else None
    return restored, sanitize_result_meta(envelope.get("result_meta"))
