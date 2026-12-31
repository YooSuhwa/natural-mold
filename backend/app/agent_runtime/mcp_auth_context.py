"""Runtime handling of typed MCP auth errors (plan 11.4, 11.4.1, 11.5; F-12).

``McpAuthContext`` is built from one MCP tool config (``build_tools_config``) and
holds no secret: only ids, the server's display name, who can fix the
connection and the previously granted OAuth scope. ``auth_error_result`` turns
a ``McpAuthError`` into the error ToolMessage payload every surface reads the
same way: model-visible text plus an ``mcp_auth_error`` artifact that carries
the 11.5 ``auth_required`` interrupt payload (``ConnectionGuardMiddleware``,
F-07/G-03, lifts it into the actual interrupt; trigger runs end ``blocked``).

* ``auth_required`` (401) marks the credential ``auth_needed`` (and evicts its
  cached MCP tools) only when the run actor owns it and the server said
  ``invalid_token``; otherwise the typed error is returned without a write.
* ``insufficient_scope`` asks for ``reason=scope_upgrade`` with the merged scope
  (F-15 ``plan_scope_step_up``); the same server and tool step up at most
  ``MAX_STEP_UP_ATTEMPTS`` times per conversation (the budget survives the
  runtime rebuild that a ``retry`` resume does; trigger runs: per run), then the
  call just fails. The budget lives in process memory; with the runtime flag a
  conversation run also keeps the count in ``metadata_json["scope_upgrade_attempts"]``
  (by server id, then tool name; 3-3), so a run another worker resumes or starts
  continues it (the larger of the two counts wins). Merged scopes over
  ``MAX_SCOPE_CHARS``/``MAX_SCOPES`` are refused.
* ``permission_denied`` (other 403) is a permission error: no interrupt.
"""

from __future__ import annotations

import logging
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal
from urllib.parse import urlparse

from sqlalchemy import Select, and_, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.mcp_auth_errors import McpAuthError
from app.credentials.connection_requirements import runtime_enabled
from app.credentials.mcp_oauth_step_up import ScopeStepUpBudget, merge_scopes, plan_scope_step_up
from app.database import SessionTenant, async_session, tenant_session
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential

logger = logging.getLogger(__name__)
ARTIFACT_KEY = "mcp_auth_error"
_BUDGET_LIMIT = 1024
MAX_SCOPE_CHARS = 1024
MAX_SCOPES = 64
_BUDGETS: OrderedDict[str, ScopeStepUpBudget] = OrderedDict()
_OAUTH_FIELDS = ("access_token", "refresh_token", "client_id")
ATTEMPTS_KEY: Final = "scope_upgrade_attempts"
_MAX_CHAIN: Final = 64


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class McpAuthContext:
    server_url: str
    server_name: str
    server_id: str | None
    credential_id: str | None
    credential_mode: str
    fixable_by: Literal["me", "owner"]
    connect_kind: Literal["oauth", "api_key", "binding"]
    granted_scope: str | None
    conversation_id: str | None
    run_source: str | None
    tenant_id: str | None
    definition_key: str | None = None
    resource_type: str = "mcp_server"
    """``tool``: a built-in tool's provider 401 (3-5); ``server_*`` then name the tool."""
    credential_read_at: datetime | None = None
    """When the run read the credential: a 401 marks it only if it is unchanged since, so a
    stale token's 401 does not mark a credential another run has just refreshed."""

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> McpAuthContext | None:
        url = str(config.get("mcp_server_url") or "")
        if not url:
            return None
        values = config.get("credentials")
        values = values if isinstance(values, dict) else {}
        mode = str(config.get("credential_mode") or "shared")
        credential_id = config.get("credential_id")
        if credential_id is None and mode == "per_user":
            kind: Literal["oauth", "api_key", "binding"] = "binding"
        elif any(values.get(field) for field in _OAUTH_FIELDS):
            kind = "oauth"
        else:
            kind = "api_key"
        read_at = config.get("credential_read_at")
        scope = values.get("scope")
        fixable = "owner" if config.get("credential_fixable_by") == "owner" else "me"
        return cls(
            server_url=url,
            credential_read_at=datetime.fromisoformat(read_at)
            if isinstance(read_at, str)
            else None,
            server_name=str(config.get("mcp_server_name") or urlparse(url).hostname or url),
            server_id=str(config["mcp_server_id"]) if config.get("mcp_server_id") else None,
            credential_id=str(credential_id) if credential_id else None,
            credential_mode=mode,
            fixable_by=fixable,
            connect_kind=kind,
            granted_scope=str(scope) if scope else None,
            conversation_id=str(config["conversation_id"])
            if config.get("conversation_id")
            else None,
            run_source=str(config["run_source"]) if config.get("run_source") else None,
            tenant_id=str(config["tenant_id"]) if config.get("tenant_id") else None,
            definition_key=str(config["credential_definition_key"])
            if config.get("credential_definition_key")
            else None,
        )


def mcp_auth_fields(
    server: Any, resolved: Any, actor_user_id: object, identity: Any = None
) -> dict[str, Any]:
    """Tool-config fields ``build_tools_config`` adds to an MCP entry (no secrets)."""

    source = getattr(identity, "source", None)
    owner = resolved.credential_subject_id if resolved is not None else server.user_id
    shared = vars(server).get("credential") if hasattr(server, "__dict__") else None
    return {
        "mcp_server_name": server.name,
        "credential_read_at": getattr(resolved, "credential_read_at", None),
        "credential_id": str(resolved.credential_id) if resolved is not None else None,
        "credential_definition_key": getattr(server, "credential_definition_key", None)
        or getattr(shared, "definition_key", None),
        "credential_mode": "per_user" if server.credential_mode == "per_user" else "shared",
        "credential_fixable_by": "me" if str(owner) == str(actor_user_id) else "owner",
        "run_source": None if source is None else str(getattr(source, "value", source)),
    }


def budget_scope(context: McpAuthContext, run_id: str | None) -> str:
    """Conversation runs share the cap across ``retry`` resumes; trigger runs
    (and runs without a conversation) are capped per run, never agent-wide."""

    if context.conversation_id and context.run_source != "trigger":
        return f"conversation:{context.conversation_id}"
    if run_id:
        return f"run:{run_id}"
    return f"call:{uuid.uuid4()}"


def _scope_too_large(scope: str) -> bool:
    return len(scope) > MAX_SCOPE_CHARS or len(scope.split()) > MAX_SCOPES


def step_up_budget(scope: str) -> ScopeStepUpBudget:
    budget = _BUDGETS.get(scope)
    if budget is None:
        budget = _BUDGETS[scope] = ScopeStepUpBudget()
        while len(_BUDGETS) > _BUDGET_LIMIT:
            _BUDGETS.popitem(last=False)
    _BUDGETS.move_to_end(scope)
    return budget


def _interrupt(error: McpAuthError, context: McpAuthContext, tool_name: str) -> dict[str, Any]:
    item = {
        "resource_type": context.resource_type,
        "resource_id": context.server_id,
        "resource_name": context.server_name,
        "tool_names": [tool_name],
        "credential_id": context.credential_id,
        "definition_key": context.definition_key,
        "fixable_by": context.fixable_by,
        "connect": {"kind": context.connect_kind},
    }
    return {
        "type": "auth_required",
        "reason": error.reason,
        "items": [item],
        "allowed_decisions": ["respond"],
    }


@dataclass(frozen=True, slots=True)
class _StoredRun:
    run_id: uuid.UUID
    conversation_id: uuid.UUID
    tenant: SessionTenant
    resource_id: str


def _stored_run(context: McpAuthContext, run_id: str | None) -> _StoredRun | None:
    """The run that keeps the step-up count (3-3): a conversation run, with the runtime flag,
    calling a server that has an id. Otherwise process memory alone counts, as before."""

    run, conversation = _uuid(run_id), _uuid(context.conversation_id)
    tenant = _uuid(context.tenant_id)
    if (
        run is None
        or conversation is None
        or tenant is None
        or not context.server_id
        or context.run_source == "trigger"
        or not runtime_enabled()
    ):
        return None
    return _StoredRun(run, conversation, SessionTenant(tenant), context.server_id)


async def _stored_attempts(db: AsyncSession, run: ConversationRun) -> dict[str, Any]:
    """The run's count, or the one it starts from: a resume run its parent's, any other run
    the conversation's latest earlier run's. A run without one starts from nothing."""

    current = run
    for _ in range(_MAX_CHAIN):
        value = (current.metadata_json or {}).get(ATTEMPTS_KEY)
        if isinstance(value, dict):
            return value
        if current.source != "resume" or current.parent_run_id is None:
            break
        parent = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.id == current.parent_run_id,
                ConversationRun.conversation_id == run.conversation_id,
            )
        )
        if parent is None:
            return {}
        current = parent
    else:
        return {}
    latest = await db.scalar(
        select(ConversationRun.metadata_json)
        .where(
            ConversationRun.conversation_id == run.conversation_id,
            ConversationRun.created_at < current.created_at,
            ConversationRun.metadata_json[ATTEMPTS_KEY].as_string().is_not(None),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    value = (latest or {}).get(ATTEMPTS_KEY)
    return value if isinstance(value, dict) else {}


def _count(attempts: dict[str, Any], resource_id: str, tool_name: str) -> int:
    tools = attempts.get(resource_id)
    value = tools.get(tool_name) if isinstance(tools, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _run_statement(stored: _StoredRun) -> Select[tuple[ConversationRun]]:
    return select(ConversationRun).where(
        ConversationRun.id == stored.run_id,
        ConversationRun.conversation_id == stored.conversation_id,
    )


async def _used_attempts(stored: _StoredRun, tool_name: str) -> int:
    try:
        async with tenant_session(stored.tenant, maker=async_session) as db:
            run = await db.scalar(_run_statement(stored))
            if run is None:
                return 0
            return _count(await _stored_attempts(db, run), stored.resource_id, tool_name)
    except Exception:
        logger.warning("step-up count unavailable run_id=%s", stored.run_id, exc_info=True)
        return 0


async def _record_attempts(stored: _StoredRun, tool_name: str, used: int) -> None:
    """Merge ``used`` into the run's count under the run row lock, re-reading the metadata so
    only ``ATTEMPTS_KEY`` changes (best effort: process memory still counts)."""

    try:
        async with tenant_session(stored.tenant, maker=async_session) as db:
            run = await db.scalar(
                _run_statement(stored).with_for_update().execution_options(populate_existing=True)
            )
            if run is None:
                return
            attempts = {
                key: dict(value)
                for key, value in (await _stored_attempts(db, run)).items()
                if isinstance(value, dict)
            }
            count = max(_count(attempts, stored.resource_id, tool_name), used)
            attempts.setdefault(stored.resource_id, {})[tool_name] = count
            run.metadata_json = {**(run.metadata_json or {}), ATTEMPTS_KEY: attempts}
            await db.commit()
    except Exception:
        logger.warning("step-up count not recorded run_id=%s", stored.run_id, exc_info=True)


async def _step_up(
    error: McpAuthError, context: McpAuthContext, tool_name: str, run_id: str | None
) -> dict | None:
    challenge = error.challenge
    if challenge is None:
        return None
    if _scope_too_large(merge_scopes(context.granted_scope, challenge.scope)):
        return None
    budget = step_up_budget(budget_scope(context, run_id))
    stored = _stored_run(context, run_id)
    resource = context.server_id or context.server_url
    key = (resource, tool_name)
    if stored is not None:
        used = await _used_attempts(stored, tool_name)
        budget.attempts[key] = max(budget.attempts.get(key, 0), used)
    planned = plan_scope_step_up(
        credential_data={"scope": context.granted_scope},
        challenge=challenge,
        budget=budget,
        resource=resource,
        resource_name=context.server_name,
        tool_name=tool_name,
        credential_id=_uuid(context.credential_id),
        fixable_by=context.fixable_by,
        resource_id=context.server_id,
    )
    if planned is None:
        return None
    if stored is not None:
        await _record_attempts(stored, tool_name, budget.attempts[key])
    for item in planned.interrupt["items"]:
        item["definition_key"] = context.definition_key
    return planned.interrupt


_MESSAGES = {
    "auth_required": "the MCP connection needs to be authorized again",
    "insufficient_scope": "the MCP connection needs additional permission (scope)",
    "permission_denied": "the MCP server denied permission for this call",
}


def _should_mark(error: McpAuthError, context: McpAuthContext) -> bool:
    """Only the actor's own credential, bound to this server, on ``invalid_token``.

    A shared credential owned by someone else is never flipped by another
    member's run (the owner is asked instead: ``fixable_by=owner``).
    """

    return (
        context.fixable_by == "me"
        and context.credential_id is not None
        and error.error_code == "invalid_token"
    )


async def auth_error_result(
    error: McpAuthError,
    context: McpAuthContext | None,
    tool_name: str,
    *,
    run_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Model-visible error text and the ``mcp_auth_error`` artifact."""

    interrupt: dict[str, Any] | None = None
    exhausted = False
    if context is not None and error.kind == "auth_required":
        interrupt = _interrupt(error, context, tool_name)
        if _should_mark(error, context):
            await mark_credential_auth_needed(context)
    elif context is not None and error.kind == "insufficient_scope":
        interrupt = await _step_up(error, context, tool_name, run_id)
        exhausted = interrupt is None
    detail = _MESSAGES[error.kind] + (" (step-up limit reached)" if exhausted else "")
    payload: dict[str, Any] = {
        "kind": error.kind,
        "status_code": error.status_code,
        "reason": error.reason if error.kind != "permission_denied" else None,
        "server_id": context.server_id if context else None,
        "credential_id": context.credential_id if context else None,
        "step_up_exhausted": exhausted,
        "call_unsent": error.call_unsent,
        "interrupt": interrupt,
    }
    content = f"[MCP Auth Error] {tool_name}: {error.kind} (HTTP {error.status_code}): {detail}"
    return content, {ARTIFACT_KEY: payload}


_SUBSTITUTE_REASONS = {"missing": "auth_needed", "expired": "expired"}
_CARDLESS = {"transient": "temporarily_unavailable", "owner_repair": "owner_reconnect_required"}


def substitute_result(requirement: dict[str, Any], tool_name: str) -> tuple[str, dict[str, Any]]:
    """The auth error result of a connection substitute's call (3-4): the ``mcp_auth_error``
    artifact asks for the left-out server's requirement (its reason and connect kind, as an
    optional item), the call never reached a server and nothing is written. One the runner
    cannot fix is only told to the model."""

    resource = requirement.get("resource") or {}
    connect = requirement.get("connect") or {}
    reason = str(requirement.get("reason") or "missing")
    if code := _CARDLESS.get(reason):
        from app.agent_runtime.runtime.connection_guard_items import DETAILS

        return f"[Connection Guard] {tool_name}: {code}: {DETAILS[code]}", {}
    item: dict[str, Any] = {
        "resource_type": resource.get("type") or "mcp_server",
        "resource_id": resource.get("id"),
        "resource_name": resource.get("name") or "",
        "tool_names": [tool_name],
        "credential_id": connect.get("credential_id"),
        "definition_key": connect.get("definition_key"),
        "fixable_by": "me" if requirement.get("fixable_by") == "me" else "owner",
        "connect": {"kind": connect.get("kind")},
        "reason": reason,
        "required": False,
    }
    if reason == "scope_upgrade" and connect.get("scope"):
        item["connect"]["scope"] = connect["scope"]
    interrupt = {
        "type": "auth_required",
        "reason": _SUBSTITUTE_REASONS.get(reason, reason),
        "items": [item],
        "allowed_decisions": ["respond"],
    }
    payload: dict[str, Any] = {
        "kind": "insufficient_scope" if reason == "scope_upgrade" else "auth_required",
        "status_code": None,
        "reason": interrupt["reason"],
        "server_id": resource.get("id"),
        "credential_id": connect.get("credential_id"),
        "step_up_exhausted": False,
        "call_unsent": True,
        "interrupt": interrupt,
    }
    content = (
        f"[MCP Auth Error] {tool_name}: auth_required: the connection this tool needs is not "
        "set up for this run. Only the main agent can ask the user for it. A subagent must not try "
        "again: it reports that the main agent has to call this tool itself"
    )
    return content, {ARTIFACT_KEY: payload}


async def mark_credential_auth_needed(context: McpAuthContext) -> None:
    """``active`` → ``auth_needed`` on the run's credential (own session; best effort),
    left as it is when it changed after ``credential_read_at`` (a write moves
    ``updated_at``, a token refresh ``connection_kept_at``). The connection revision stays
    (``Credential.connection_revision``): the mark records the token's state, as a refresh
    does."""

    credential_id, tenant_id = _uuid(context.credential_id), _uuid(context.tenant_id)
    if credential_id is None or tenant_id is None:
        return
    from app.agent_runtime.mcp_tool_cache import invalidate_mcp_tool_cache

    invalidate_mcp_tool_cache(credential_id=str(credential_id))
    scope = SessionTenant(tenant_id)
    read_at = context.credential_read_at
    unchanged = (
        and_(
            Credential.updated_at <= read_at,
            or_(Credential.connection_kept_at.is_(None), Credential.connection_kept_at <= read_at),
        )
        if read_at is not None
        else true()
    )
    try:
        async with tenant_session(scope, maker=async_session) as db:
            await db.execute(
                update(Credential)
                .where(Credential.id == credential_id, Credential.status == "active", unchanged)
                .values(
                    status="auth_needed",
                    updated_at=Credential.updated_at,
                    connection_kept_at=datetime.now(UTC).replace(tzinfo=None),
                )
            )
            await db.commit()
    except Exception:
        logger.warning("could not mark MCP credential %s auth_needed", credential_id)


__all__ = [
    "ARTIFACT_KEY",
    "ATTEMPTS_KEY",
    "McpAuthContext",
    "auth_error_result",
    "mark_credential_auth_needed",
    "mcp_auth_fields",
    "budget_scope",
    "step_up_budget",
    "substitute_result",
]
