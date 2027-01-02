"""Typed refusals and the bundled ``auth_required`` interrupt (plan 11.4, 11.5; F-07).

``ConnectionGuardMiddleware`` answers a blocked tool call with an error ToolMessage
that keeps the call's ``tool_call_id`` (so the ToolNode never runs it) and collects
every connection problem of one model step into ONE 11.5 interrupt payload:

    {"type": "auth_required", "reason": ..., "items": [...], "allowed_decisions": ["respond"]}

Items of the same connection are merged (``tool_names`` unioned). The resume answer is
the existing ``Decision`` (``{"type": "respond", "message": "retry"|"skip"|"cancel"}``),
bare or inside the HITL ``{"decisions": [...]}`` envelope. ``fixable_by=owner`` items are
never asked of the runner: the owner is notified instead (14.2
``connection.owner_needed``). Nothing here carries a secret value.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal

from langchain_core.messages import ToolMessage
from langchain_core.messages.tool import ToolCall

from app.authz.notification_events import owner_needed

logger = logging.getLogger(__name__)

ARTIFACT_KEY = "connection_guard"
MCP_AUTH_ARTIFACT_KEY = "mcp_auth_error"
BINDING_REQUIRED = "credential_binding_required"
AuthDecision = Literal["retry", "skip", "cancel"]
_DECISIONS: tuple[AuthDecision, ...] = ("retry", "skip", "cancel")
_ITEM_KEY_FIELDS = ("resource_type", "credential_id", "fixable_by", "connect")

_NO_SIGN_IN_TALK = "do not ask for account details or explain how to sign in"
DETAILS = {
    "permission_required": "this run is not allowed to use this tool",
    "auth_required": "the connection this tool needs is not usable; it must be reconnected; "
    + _NO_SIGN_IN_TALK,
    "tool_not_allowed": "this tool is not part of the agent's authorized tools",
    "authz_unavailable": "permission could not be checked; try again later",
    "owner_reconnect_required": "the connection must be repaired by its owner; " + _NO_SIGN_IN_TALK,
    "temporarily_unavailable": "the service cannot be reached for now; try again later",
    "skipped": "skipped by the user; " + _NO_SIGN_IN_TALK,
    "cancelled": "the run was cancelled by the user",
    "reconnected": "the connection was updated; call the tool again if it is still needed",
}


class ConnectionBlockedError(RuntimeError):
    """A run nobody can answer (trigger, invoke API) needs a connection: it ends blocked.

    ``code`` is the run's recorded reason (``run_error_codes``); ``payload`` is the
    11.5 interrupt the run would have raised (no secrets).
    """

    def __init__(self, payload: Mapping[str, Any]) -> None:
        super().__init__("auth_required")
        self.code = "auth_required"
        self.payload = dict(payload)


def refusal(call: ToolCall, code: str) -> ToolMessage:
    """Error ToolMessage for ``call`` (same ``tool_call_id``) with a typed artifact."""

    name = call["name"]
    return ToolMessage(
        f"[Connection Guard] {name}: {code}: {DETAILS.get(code, code)}",
        tool_call_id=call["id"] or "",
        name=name,
        status="error",
        artifact={ARTIFACT_KEY: {"code": code}},
    )


def resolved(message: ToolMessage, code: str) -> ToolMessage:
    """Replace an answered auth-error ToolMessage (same message id) after the user decided."""

    artifact = dict(message.artifact) if isinstance(message.artifact, Mapping) else {}
    auth = artifact.get(MCP_AUTH_ARTIFACT_KEY)
    if isinstance(auth, Mapping):
        artifact[MCP_AUTH_ARTIFACT_KEY] = {**auth, "interrupt": None}
    artifact[ARTIFACT_KEY] = {"code": code}
    name = message.name or "tool"
    content = f"[Connection Guard] {name}: {code}: {DETAILS[code]}"
    return message.model_copy(update={"content": content, "artifact": artifact})


def bundle(problems: Iterable[tuple[str, Mapping[str, Any]]]) -> dict[str, Any] | None:
    """One 11.5 payload for ``(reason, item)`` pairs; ``None`` when there is nothing."""

    merged: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []
    own: dict[str, str] = {}
    for reason, item in problems:
        fields = {k: item.get(k) for k in _ITEM_KEY_FIELDS}
        fields["resource"] = item.get("resource_id") or item.get("resource_name")
        key = json.dumps(fields, sort_keys=True, default=str)
        entry = merged.get(key)
        names = [str(name) for name in item.get("tool_names") or ()]
        if entry is None:
            merged[key] = {**item, "tool_names": list(dict.fromkeys(names))}
            own[key] = reason
        else:
            entry["tool_names"] += [name for name in names if name not in entry["tool_names"]]
        if reason not in reasons:
            reasons.append(reason)
    if not merged:
        return None
    if len(reasons) > 1:
        for key, entry in merged.items():
            entry.setdefault("reason", own[key])
    return {
        "type": "auth_required",
        "reason": reasons[0] if len(reasons) == 1 else "auth_needed",
        "items": list(merged.values()),
        "allowed_decisions": ["respond"],
    }


def decision_of(response: object) -> AuthDecision | None:
    """``retry``/``skip``/``cancel`` from a resume value; ``None`` asks again."""

    message: object = response
    if isinstance(response, Mapping):
        decisions = response.get("decisions")
        candidates = decisions if isinstance(decisions, list) else [response]
        message = next(
            (
                item.get("message")
                for item in candidates
                if isinstance(item, Mapping) and item.get("type") == "respond"
            ),
            None,
        )
    for decision in _DECISIONS:
        if message == decision:
            return decision
    return None


def auth_interrupt_of(
    message: ToolMessage, *, resource: tuple[str, str] | None = None
) -> dict[str, Any] | None:
    """The 11.5 payload an executed call asked for (F-12 artifact or a binding error).

    ``resource`` is the called tool's ``(type, id)``, for the binding error's item.
    """

    artifact = message.artifact if isinstance(message.artifact, Mapping) else {}
    auth = artifact.get(MCP_AUTH_ARTIFACT_KEY)
    if isinstance(auth, Mapping) and isinstance(auth.get("interrupt"), Mapping):
        return dict(auth["interrupt"])
    if isinstance(message.content, str) and message.content.startswith(BINDING_REQUIRED):
        item = {
            "resource_type": resource[0] if resource else "tool",
            "resource_id": resource[1] if resource else None,
            "resource_name": message.name or "tool",
            "tool_names": [message.name or "tool"],
            "credential_id": None,
            "fixable_by": "me",
            "connect": {"kind": "binding"},
        }
        return {"type": "auth_required", "reason": "auth_needed", "items": [item]}
    return None


_REFUSED: ContextVar[list[dict[str, Any]] | None] = ContextVar("connection_refusals", default=None)


@contextmanager
def watch_refused_connections(seen: list[dict[str, Any]]) -> Iterator[None]:
    """Inside the block a subagent graph's connection refusals (``refuse`` mode) add their
    requirements (internal form, ``required=False``: the run answered without the tool) to
    ``seen``, which the run keeps with its left-out tools when it ends (5, subagents)."""
    token = _REFUSED.set(seen)
    try:
        yield
    finally:
        _REFUSED.reset(token)


def watching_refused_connections() -> bool:
    return _REFUSED.get() is not None


def note_refused_connections(
    problems: Iterable[tuple[str | None, Mapping[str, Any]]], *, requester_user_id: object
) -> None:
    """Add the requirements of refused calls' ``(reason, item)`` pairs to the watching run
    (nothing when none watches), one entry per resource and fixing user."""
    seen = _REFUSED.get()
    if seen is None:
        return
    from app.credentials.connection_requirements import from_guard_item

    for reason, item in problems:
        found = from_guard_item(
            {**item, "required": False}, requester_user_id=requester_user_id, reason=reason
        )
        known = next((entry for entry in seen if _refusal_key(entry) == _refusal_key(found)), None)
        if known is None:
            seen.append(found)
            continue
        known["tool_names"] += [n for n in found["tool_names"] if n not in known["tool_names"]]


def _refusal_key(req: Mapping[str, Any]) -> tuple[object, object, object]:
    resource = req["resource"]
    return resource["type"], resource["id"] or resource["name"], req["fixable_by"]


_NOTIFIED: OrderedDict[tuple[str, str], bool] = OrderedDict()
"""(run, credential) keys handled, with whether the owner got a notice for it."""
_NOTIFIED_LIMIT = 4096
OWNER_NOTIFY_TIMEOUT = 2.0


async def notify_owner(
    items: Iterable[Mapping[str, Any]], *, run: str, tenants: Mapping[str, str]
) -> list[str]:
    """Owner notification for ``fixable_by=owner`` connections (11.5), once per
    (run, credential) — a resumed node re-runs its hooks — delivered as the 14.2
    ``connection.owner_needed`` notification (H-02; merged per credential for 24 hours).

    ``tenants`` maps a credential id to its company; an item without one is skipped.
    Returns the credential ids of ``items`` whose owner got (or had merged) a notice, in
    this call or an earlier one for the same ``run``.
    """

    fresh: dict[tuple[str, str], Mapping[str, Any]] = {}
    notified: list[str] = []
    for item in items:
        key = (run, str(item.get("credential_id") or item.get("resource_name")))
        if key in _NOTIFIED or key in fresh:
            if _NOTIFIED.get(key) and key[1] not in notified:
                notified.append(key[1])
            continue
        fresh[key] = item
        logger.info(
            "connection_guard owner_notification resource_type=%s resource_name=%s "
            "credential_id=%s tools=%s",
            item.get("resource_type"),
            item.get("resource_name"),
            item.get("credential_id"),
            ",".join(str(name) for name in item.get("tool_names") or ()),
        )
    if not fresh:
        return notified
    try:
        sent = await asyncio.wait_for(owner_needed(fresh.values(), tenants), OWNER_NOTIFY_TIMEOUT)
    except TimeoutError:
        logger.warning("connection_guard owner_notification timed out")
        return notified
    if sent is None:
        return notified
    written = {str(credential_id) for credential_id in sent}
    for key in fresh:
        _NOTIFIED[key] = key[1] in written
        if key[1] in written and key[1] not in notified:
            notified.append(key[1])
    while len(_NOTIFIED) > _NOTIFIED_LIMIT:
        _NOTIFIED.popitem(last=False)
    return notified


__all__ = [
    "ARTIFACT_KEY",
    "AuthDecision",
    "ConnectionBlockedError",
    "auth_interrupt_of",
    "bundle",
    "decision_of",
    "note_refused_connections",
    "notify_owner",
    "refusal",
    "resolved",
    "watch_refused_connections",
    "watching_refused_connections",
]
