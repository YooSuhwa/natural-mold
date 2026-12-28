"""High-level tool runner — turns a :class:`Tool` ORM row into a runner call.

Responsibilities split between this module and the per-definition runner
coroutine:

- **runner.py** takes the credential resolved for the caller (shared: the tool's,
  per_user: the caller's own connection; :mod:`app.credentials.run_resolution`),
  validates required parameters, opens an ``outbound_http_client`` (SSRF guard;
  the credential's allowed hosts bound per request), and dispatches to the runner.
- **definitions/*.py** owns the actual side-effect (HTTP call, API client,
  message format).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.credentials import connection_requirements as requirements
from app.credentials.boundary import ResolvedCredential
from app.credentials.run_resolution import RunCredentialResolver
from app.credentials.run_subject import subject_for_caller
from app.error_codes import credential_not_found
from app.exceptions import ValidationError
from app.models.tool import Tool
from app.outbound.client import outbound_http_client
from app.outbound.destination import CredentialDestination
from app.tenancy.limit_usage import Subject
from app.tools.domain import ToolDefinition, ToolRunContext
from app.tools.execution_scope import ToolRunOptions, ToolRunTarget, load_execution_tool
from app.tools.parameters import FieldDef


class ToolRunError(RuntimeError):
    """Raised when a tool can't be executed (config / validation problem)."""

    def __init__(self, message: str, *, connection: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.connection = connection


@dataclass
class ToolRunResult:
    """Outcome of :func:`run_tool`. Always JSON-serializable."""

    success: bool
    result: Any = None
    error: str | None = None
    http_status: int | None = None
    duration_ms: int = 0
    connection: list[dict[str, Any]] | None = None
    """The caller's public connection requirements when the connection stopped the run."""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "success": self.success,
            "result": self.result,
            "error": self.error,
            "http_status": self.http_status,
            "duration_ms": self.duration_ms,
        }
        if self.connection:
            out["connection"] = requirements.details_of(self.connection)
        return out


def _validate_parameters(fields: list[FieldDef], values: dict[str, Any]) -> dict[str, Any]:
    """Apply defaults + required checks. Returns a normalized dict."""

    normalized: dict[str, Any] = {}
    for spec in fields:
        if spec.name in values and values[spec.name] is not None:
            normalized[spec.name] = values[spec.name]
        elif spec.default is not None:
            normalized[spec.name] = spec.default
        elif spec.required:
            raise ToolRunError(f"required parameter '{spec.name}' is missing")
    for k, v in values.items():
        normalized.setdefault(k, v)
    return normalized


async def _load_credential(
    db: AsyncSession, tool: Tool, context: OrgContext
) -> ResolvedCredential | None:
    resolver = RunCredentialResolver(db, subject_for_caller(context))
    try:
        resolved = await resolver.tool(tool)
    except ValidationError as error:
        if error.code != "CREDENTIAL_SUBJECT_MISMATCH":
            raise
        raise credential_not_found() from None
    if resolver.missing:
        raise ToolRunError(
            "credential_binding_required: 이 도구에 내 계정을 먼저 연결해 주세요",
            connection=_missing_connection(resolver, tool, context),
        )
    return resolved


def _missing_connection(
    resolver: RunCredentialResolver, tool: Tool, context: OrgContext
) -> list[dict[str, Any]] | None:
    """What the tool page's card asks the caller to connect (card flag). The caller edits
    the tool, so they may see its configuration."""
    if not requirements.card_enabled():
        return None
    found = requirements.from_missing(
        resolver.connection_missing, None, requester_user_id=context.user_id
    )
    return [
        requirements.to_public(req, viewer_user_id=context.user_id, can_view_config=True)
        for req in found
    ] or None


async def run_tool(
    db: AsyncSession, target: ToolRunTarget, options: ToolRunOptions
) -> ToolRunResult:
    """Execute ``tool`` once. Returns a structured result envelope.

    The caller (router) is responsible for HTTP-level error mapping; this
    function returns ``success=False`` instead of raising for runtime errors,
    matching the chat runtime's "tool returns error string" pattern.
    """

    from app.chat_recovery.identity import CONNECTION_REVISION
    from app.tool_gateway.availability import execution_refusal
    from app.tool_gateway.contracts import ToolCallContext
    from app.tool_gateway.executors.http import execute_request, request_call
    from app.tool_gateway.results import refused

    tool = await load_execution_tool(db, target)
    definition = options.registry.get(tool.definition_key)
    if definition is None:
        return ToolRunResult(
            success=False,
            error=f"unknown tool definition '{tool.definition_key}'",
        )
    if definition.runner is None:
        return ToolRunResult(
            success=False,
            error=f"tool definition '{tool.definition_key}' has no runner",
        )

    merged: dict[str, Any] = {**(tool.parameters or {})}
    if options.runtime_args:
        merged.update(options.runtime_args)

    identity = {
        "tenant_id": target.context.tenant_id,
        "org_id": target.context.org_id,
        "user_id": target.context.user_id,
        "tool_id": target.tool_id,
    }
    try:
        validated = _validate_parameters(definition.parameters, merged)
        call = request_call(
            definition,
            target.tool_id,
            str(uuid4()),
            options.runtime_args or {},
            validated,
            tool.credential_mode
            if tool.credential_id or tool.credential_mode == "per_user"
            else None,
        )
        if reason := await execution_refusal(
            ToolCallContext.from_config(identity, explicit_invocation=True), call, db
        ):
            return ToolRunResult(success=False, error=refused(reason).content)
        resolved = await _load_credential(db, tool, target.context)
    except ToolRunError as exc:
        return ToolRunResult(success=False, error=str(exc), connection=exc.connection)

    credentials = resolved.values.reveal() if resolved else None
    destination = CredentialDestination(resolved.allowed_hosts, True) if resolved else None
    own_client = options.http_client is None
    client = options.http_client or outbound_http_client(timeout=30.0, ssrf_guard=True)
    started = time.monotonic()

    try:
        ctx = ToolRunContext(
            parameters=validated,
            credentials=credentials,
            credential_definition_key=resolved.definition_key if resolved else None,
            http_client=client,
            search_actor=Subject(
                tenant_id=target.context.tenant_id,
                org_id=target.context.org_id,
                user_id=target.context.user_id,
                agent_id=None,
            ),
        )
        result = await execute_request(
            ToolCallContext.from_config(
                {
                    **identity,
                    "credential_id": resolved.credential_id if resolved else None,
                    "profile_id": resolved.profile_id if resolved else None,
                    CONNECTION_REVISION: resolved.connection_revision if resolved else None,
                },
                explicit_invocation=True,
            ),
            call,
            definition=definition,
            request=ctx,
            destination=destination,
            session=db,
        )
        success = result.outcome == "success"
        return ToolRunResult(
            success=success,
            result=result.content if success else None,
            error=None if success else str(result.content),
            http_status=result.http_status,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
    finally:
        if own_client:
            await client.aclose()


def _expose_definition(definition: ToolDefinition) -> dict[str, Any]:
    """Public helper used by the router catalog endpoint."""

    return definition.serialize()


__all__ = [
    "ToolRunError",
    "ToolRunResult",
    "_expose_definition",
    "run_tool",
]
