from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid as _uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx
from langchain_core.tools import ToolException
from langgraph.errors import GraphBubbleUp
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.tool_failures import (
    MAY_HAVE_RUN,
    ToolCallFailed,
    http_answer_failed,
    http_call_failed,
    http_request_errors,
    interrupted_http_request,
)
from app.chat_recovery.review_dispatch import before_transport
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.hooks import HookContext, HookResult, hooks
from app.marketplace.redaction import without_url_queries
from app.outbound.destination import (
    CredentialDestination,
    OutboundBlockedError,
    bind_destination,
    guarded_destination,
)
from app.tenancy.limit_usage import Subject
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.executors.common import descriptor
from app.tool_gateway.gateway import Gateway, enabled
from app.tool_gateway.registry import stored_aliases
from app.tool_gateway.results import refused
from app.tools.domain import ToolDefinition, ToolRunContext
from app.tools.keys import ref_from_config
from app.tools.research_errors import RESEARCH_SEARCH_KEYS, public_search_failure
from app.tools.risk import ToolRiskLevel, risk_from_definition

logger = logging.getLogger(__name__)

_CALL_FIELDS = {
    "gmail_send": {"to", "subject", "body"},
    "google_chat_message": {"message"},
    "google_calendar_event": {
        "title",
        "start_time",
        "end_time",
        "attendees",
        "description",
        "location",
    },
    "google_search_web": {"query"},
    "google_search_image": {"query"},
    "google_search_news": {"query"},
}


def _safe_uuid(value: Any) -> _uuid.UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, _uuid.UUID):
        return value
    try:
        return _uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _summarize_output(definition_key: str, output: Any) -> str | None:
    if definition_key in RESEARCH_SEARCH_KEYS:
        data = output if isinstance(output, dict) else {}
        provider = "tavily" if definition_key == "tavily_search" else data.get("provider")
        if provider not in ("tavily", "searxng"):
            provider = "unknown"
        results = data.get("results")
        count = len(results) if isinstance(results, list) else 0
        return f"provider={provider} results={count}"
    if output is None:
        return None
    text = output if isinstance(output, str) else str(output)
    return text[:200]


def _build_tool_hook_context(
    *,
    user_uuid: _uuid.UUID | None,
    tenant_uuid: _uuid.UUID | None,
    tool_uuid: _uuid.UUID | None,
    credential_uuid: _uuid.UUID | None,
    agent_uuid: _uuid.UUID | None,
    tool_name: str,
    definition_key: str,
) -> HookContext | None:
    if user_uuid is None or tenant_uuid is None:
        return None
    return HookContext(
        request_id=str(_uuid.uuid4()),
        kind="tool_call",
        user_id=user_uuid,
        started_at=datetime.now(UTC).replace(tzinfo=None),
        agent_id=agent_uuid,
        tool_id=tool_uuid,
        credential_id=credential_uuid,
        metadata={"tool_name": tool_name, "definition_key": definition_key},
        tenant_id=tenant_uuid,
    )


AuthRejection = Callable[[str, str | None], Awaitable[tuple[str, dict[str, Any]] | None]]


@dataclass(slots=True)
class HttpExecutor:
    tool: ToolDescriptor
    operation: Callable[..., Awaitable[Any]] = field(repr=False)
    trial: bool = False
    track_request: bool = field(default=False, kw_only=True)
    _on_rejection: AuthRejection | None = field(default=None, repr=False)

    def on_auth_rejection(self, handler: AuthRejection) -> None:
        self._on_rejection = handler

    @property
    def kind(self) -> ExecutorKind:
        return "http"

    async def describe(self, ctx: ToolCallContext) -> tuple[ToolDescriptor, ...]:
        return (self.tool,)

    async def invoke(
        self,
        ctx: ToolCallContext,
        call: PreparedCall,
        account: Any,
        *,
        deadline: float,
    ) -> ToolResult:
        result = await self._attempt(ctx, call, deadline)
        if result.outcome != "success" and self.tool.source_name in RESEARCH_SEARCH_KEYS:
            from app.chat_recovery.search_dispatch import current_search_dispatch

            scope = current_search_dispatch()
            if scope and scope.started:
                return ToolResult("unknown", MAY_HAVE_RUN, may_have_run=True)
        return result

    async def _attempt(
        self, ctx: ToolCallContext, call: PreparedCall, deadline: float
    ) -> ToolResult:
        name = self.tool.call_name
        try:
            with http_request_errors() if self.track_request else nullcontext():
                async with asyncio.timeout_at(deadline):
                    output = await self.operation(**call.arguments)
            return ToolResult("success", output, http_status=_status(output))
        except (GateRejected, GraphBubbleUp):
            raise
        except ToolCallFailed as failed:
            return _failed(failed)
        except ToolException as failure:
            return ToolResult("tool_error", str(failure))
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            if self.trial and isinstance(error, OutboundBlockedError):
                return refused("destination_denied", str(error))
            if (
                isinstance(error, httpx.HTTPStatusError)
                and error.response.status_code == 401
                and self._on_rejection
            ):
                rejection = await self._on_rejection(name, ctx.run_id)
                if rejection:
                    content, artifact = rejection
                    return ToolResult("tool_error", content, artifact, http_status=401)
            return _failed(http_call_failed(name, error))
        except TimeoutError:
            if self.tool.risk.risk_level == ToolRiskLevel.READ_ONLY:
                return ToolResult("timeout", "제한 시간 안에 응답이 오지 않았습니다.")
            return ToolResult("unknown", MAY_HAVE_RUN, may_have_run=True, write_failure="timeout")
        except Exception as error:
            if self.trial:
                if self.tool.source_name in RESEARCH_SEARCH_KEYS:
                    failure = public_search_failure(error)
                    return ToolResult("tool_error", str(failure), http_status=failure.http_status)
                if isinstance(error, ValueError):
                    if "not allowed when a credential" in str(error):
                        return refused(
                            "invalid_arguments",
                            "Authentication headers are not allowed when a credential is attached.",
                        )
                    if "credential" in str(error).lower():
                        return refused(
                            "connection_required", "The required credential is missing or invalid."
                        )
            if self.tool.risk.risk_level != ToolRiskLevel.READ_ONLY:
                return ToolResult("unknown", MAY_HAVE_RUN, may_have_run=True)
            return ToolResult(
                "tool_error", "도구를 실행하지 못했습니다. 도구 설정을 확인해 주세요."
            )


def _status(output: Any) -> int | None:
    value = output.get("http_status") if isinstance(output, dict) else None
    return value if type(value) is int and 100 <= value <= 599 else None


def _failed(error: ToolCallFailed) -> ToolResult:
    return ToolResult(
        error.outcome,
        str(error),
        may_have_run=error.may_have_run,
        write_failure=error.write_failure,
        http_status=error.response.status_code if error.response else None,
    )


def runtime_executor(
    tool_config: dict[str, Any],
    definition: ToolDefinition,
    safe_name: str,
    description: str,
    schema: Mapping[str, Any],
    get_client: Callable[[], httpx.AsyncClient],
) -> HttpExecutor:
    definition_key = definition.key
    stored_params = dict(tool_config.get("parameters") or {})
    credentials = tool_config.get("credentials")
    destination = CredentialDestination.from_config(tool_config.get("credential_destination"))

    runner = definition.runner
    if runner is None:
        raise ValueError("tool_unavailable")

    tool_uuid = _safe_uuid(tool_config.get("tool_id"))
    credential_id = tool_config.get("credential_id")
    credential_uuid = _safe_uuid(credential_id)
    user_uuid = _safe_uuid(tool_config.get("user_id"))
    tenant_uuid = _safe_uuid(tool_config.get("tenant_id"))
    agent_uuid = _safe_uuid(tool_config.get("agent_id"))
    org_uuid = _safe_uuid(tool_config.get("org_id"))
    scope_user_uuid = _safe_uuid(tool_config.get("scope_user_id", user_uuid))
    search_actor = (
        Subject(
            tenant_id=tenant_uuid, org_id=org_uuid, user_id=scope_user_uuid, agent_id=agent_uuid
        )
        if tenant_uuid is not None and org_uuid is not None and scope_user_uuid is not None
        else None
    )
    tool_display_name = tool_config.get("name") or definition.display_name

    async def _invoke(**runtime_args: Any) -> Any:
        from app.conversation_gate.private_inputs import (
            authorize_arguments,
            gmail_recipient,
            restore,
            scrub,
        )

        if not enabled("http") and tenant_uuid is not None and tool_uuid is not None:
            from app.authz import tool_blocks

            refusal = await tool_blocks.http_call_refusal(tenant_uuid, tool_uuid, agent_uuid)
            if refusal is not None:
                logger.warning("HTTP tool %s refused at its call: %s", tool_uuid, refusal)
                raise ToolCallFailed(str(refused(refusal).content))
        visible = runtime_args
        if definition_key in _CALL_FIELDS:
            visible = {
                k: v
                for k, v in runtime_args.items()
                if k in _CALL_FIELDS[definition_key] and not stored_params.get(k)
            }
        merged = {**stored_params, **visible}
        reviewed = await authorize_arguments(
            f"{tool_display_name} · {definition_key}",
            [
                str(tool_uuid),
                str(credential_uuid),
                stored_params,
                destination.to_config() if destination else None,
            ],
            visible,
        )
        if reviewed is None:
            raise ToolCallFailed("Private tool call cancelled.")
        if reviewed:
            merged.update(restore(visible, reviewed))
        if definition_key == "gmail_send" and not stored_params.get("to"):
            recipient = await gmail_recipient(
                str(tool_uuid),
                str(credential_uuid),
                merged,
                approved=merged.get("to") in reviewed.values(),
            )
            if not recipient:
                raise ToolCallFailed("Recipient not confirmed. No email sent.")
            merged["to"] = recipient
        await before_transport()
        hook_ctx = _build_tool_hook_context(
            user_uuid=user_uuid,
            tenant_uuid=tenant_uuid,
            tool_uuid=tool_uuid,
            credential_uuid=credential_uuid,
            agent_uuid=agent_uuid,
            tool_name=tool_display_name,
            definition_key=definition_key,
        )
        if hook_ctx is not None:
            await hooks.run_pre(hook_ctx)
        started = time.monotonic()
        try:
            if definition_key in RESEARCH_SEARCH_KEYS:
                from app.tools.definitions.search_transport import require_managed_connection

                require_managed_connection(merged, credential_id)
            client = get_client()
            run_ctx = ToolRunContext(
                parameters=merged,
                credentials=credentials,
                credential_definition_key=tool_config.get("credential_definition_key")
                or stored_params.get("_credential_definition_key"),
                http_client=client,
                search_actor=search_actor,
            )
            with bind_destination(guarded_destination(credentials, destination)):
                if reviewed or (definition_key == "gmail_send" and not stored_params.get("to")):
                    try:
                        output = await runner(run_ctx)
                        if reviewed:
                            output = await scrub(output, reviewed)
                    except (GateRejected, GraphBubbleUp):
                        raise
                    except httpx.HTTPError as exc:
                        raise http_call_failed(safe_name, exc) from None
                    except Exception as exc:
                        detail = "Private tool call failed" if reviewed else "Gmail delivery failed"
                        if spec.risk.risk_level != ToolRiskLevel.READ_ONLY:
                            raise interrupted_http_request(exc, detail) from None
                        error = ToolCallFailed(detail)
                        error.outcome = "tool_error"
                        raise error from None
                else:
                    output = await runner(run_ctx)
        except (GateRejected, GraphBubbleUp):
            raise
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                exc.args = (without_url_queries(str(exc)),)
            if definition_key not in RESEARCH_SEARCH_KEYS:
                if hook_ctx is not None:
                    await hooks.run_failure(hook_ctx, exc)
                raise
            from app.chat_recovery.search_dispatch import local_search_rejection

            local_search_rejection(exc)
            failure = public_search_failure(exc)
            if hook_ctx is not None:
                await hooks.run_failure(hook_ctx, failure)
            raise ToolException(str(failure)) from None
        if definition_key == "http_request" and output["http_status"] >= 400:
            failed = partial(
                http_answer_failed,
                safe_name,
                output["http_status"],
                method=str(merged.get("method") or "GET"),
            )
            if hook_ctx is not None:
                await hooks.run_failure(hook_ctx, failed())
            raise failed(body=json.dumps(output, ensure_ascii=False, default=str))
        if hook_ctx is not None:
            await hooks.run_post(
                hook_ctx,
                HookResult(
                    duration_ms=int((time.monotonic() - started) * 1000),
                    output=_summarize_output(definition_key, output),
                ),
            )
        return "[]" if output == [] else output

    spec = descriptor(
        "http",
        key=ref_from_config(tool_config, name=safe_name).key,
        name=safe_name,
        source=definition_key,
        aliases=stored_aliases(tool_config),
        description=description,
        schema=schema,
        risk=risk_from_definition(definition),
        destination=[stored_params.get("url"), tool_config.get("credential_destination")],
        definition=stored_params,
        account_kind="per_user"
        if tool_config.get("credential_mode") == "per_user"
        else "shared"
        if credential_id
        else "none",
    )
    track_request = spec.risk.risk_level != ToolRiskLevel.READ_ONLY
    if track_request and not enabled("http"):

        async def legacy_request(**arguments: Any) -> Any:
            with http_request_errors():
                return await _invoke(**arguments)

        return HttpExecutor(spec, legacy_request)
    return HttpExecutor(spec, _invoke, track_request=track_request)


def request_call(
    definition: ToolDefinition,
    tool_id: _uuid.UUID,
    call_id: str,
    arguments: Mapping[str, Any],
    parameters: Mapping[str, Any],
    credential_mode: str | None,
) -> PreparedCall:
    builtin = definition.key == "builtin:web_scraper"
    spec = descriptor(
        "builtin" if builtin else "http",
        key=definition.key if builtin else f"tool:{tool_id}",
        source=definition.key,
        name=definition.key.removeprefix("builtin:"),
        description=definition.description,
        schema={"type": "object"},
        risk=risk_from_definition(definition),
        destination=parameters.get("url"),
        definition=parameters,
        account_kind="per_user"
        if credential_mode == "per_user"
        else "shared"
        if credential_mode
        else "none",
    )
    return PreparedCall(spec, call_id, dict(arguments))


async def execute_request(
    ctx: ToolCallContext,
    call: PreparedCall,
    *,
    definition: ToolDefinition,
    request: ToolRunContext,
    destination: CredentialDestination | None,
    session: AsyncSession | None = None,
) -> ToolResult:
    from app.tool_gateway.contracts import Executor
    from app.tool_gateway.executors.builtin import BuiltinExecutor

    runner = definition.runner
    if runner is None:
        return refused("tool_unavailable")
    if definition.key != call.descriptor.source_name:
        return refused("definition_changed")

    async def perform(**_arguments: Any) -> Any:
        await before_transport()
        with bind_destination(destination):
            result = await runner(request)
        status = _status(result)
        if status and status >= 400:
            raise http_answer_failed(
                definition.key, status, method=str(request.parameters.get("method") or "GET")
            )
        return result

    executor: Executor = (
        BuiltinExecutor(call.descriptor, perform)
        if call.descriptor.executor == "builtin"
        else HttpExecutor(call.descriptor, perform, trial=session is not None)
    )
    timeout = settings.tool_call_timeout
    if not enabled(executor.kind):
        return await executor.invoke(
            ctx, call, None, deadline=asyncio.get_running_loop().time() + timeout
        )
    return await Gateway(executor, timeout_seconds=timeout, session=session).execute(ctx, call)
