"""Connection requirement v1: one shape for every "connect this tool" signal.

Start-stage errors, launch-stage failures, in-run interrupts and (later) connection waits
all describe a missing or broken tool connection with the same dict::

    {"version": 1, "reason": "missing"|"expired"|"scope_upgrade"|"owner_repair"|"transient",
     "phase": "admission"|"launch"|"in_run", "required": bool,
     "resource": {"type": "mcp_server"|"tool"|"skill", "id": str, "name": str},
     "tool_names": [...], "fixable_by": "me"|"owner",
     "connect": {"kind": "oauth"|"binding"|"api_key"|"notify_owner"|"none",
                 "credential_id": str|None, "definition_key": str|None, "scope": str|None,
                 "owner_notified": bool, "owner_has_credential": bool}}

Internal values (run metadata, error details before the response) also carry
``subject_user_id``: whose connection fixes it (the credential owner, else the run
account). ``to_public`` strips it and everything a viewer may not see; the HTTP layer
applies it to every response (``publish``). No token, auth URL or PKCE value is ever
part of a requirement.
"""

from __future__ import annotations

import copy
import logging
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select

from app.config import settings
from app.exceptions import AppError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.credentials.run_subject import RunSubject
    from app.models.mcp_server import McpServer
    from app.models.tool import Tool

logger = logging.getLogger(__name__)

Reason = Literal["missing", "expired", "scope_upgrade", "owner_repair", "transient"]
Phase = Literal["admission", "launch", "in_run"]
ConnectKind = Literal["oauth", "binding", "api_key", "notify_owner", "none"]

VERSION = 1
SKIPPED_KEY = "connection_skipped"
_SUBJECT_KEY = "subject_user_id"
_PUBLIC_MARK = "_connection_public"
_CARD_FORCED: ContextVar[bool] = ContextVar("connection_card_forced", default=False)


def card_enabled() -> bool:
    return _CARD_FORCED.get() or bool(settings.tool_connection_card_enabled)


WAITABLE: frozenset[Reason] = frozenset({"missing", "expired", "owner_repair"})
"""The reasons a request waits for (2-2, 2-3): connecting fixes them."""


def wait_enabled() -> bool:
    """New connection waits are made (2-2, 2-3): the wait flag, with the card flag on."""
    return bool(settings.tool_connection_wait_enabled) and card_enabled()


def runtime_enabled() -> bool:
    """In-run changes (3-5's provider 401, 3-7's ``auth_rejected`` receipts): the runtime
    flag, with the card flag on."""
    return bool(settings.tool_connection_runtime_enabled) and card_enabled()


def waitable(items: Sequence[Mapping[str, Any]]) -> bool:
    """Every requirement is one the request can wait for; transient trouble never is."""
    return bool(items) and all(item.get("reason") in WAITABLE for item in items)


@contextmanager
def card_semantics() -> Iterator[None]:
    """Resolve with the card flag's behaviour (requirements attached, transient kept apart)
    whatever the flag says: active waits are checked to the end after it is turned off."""
    token = _CARD_FORCED.set(True)
    try:
        yield
    finally:
        _CARD_FORCED.reset(token)


def kind_for_definition(definition_key: str | None) -> ConnectKind:
    """``oauth`` when the definition can sign in (it declares a token hook), else a key."""
    from app.credentials.registry import registry

    definition = registry.get(definition_key) if definition_key else None
    return "oauth" if definition is not None and definition.pre_authentication else "api_key"


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def requirement(
    *,
    reason: Reason,
    resource_type: str,
    resource_id: object,
    resource_name: str,
    subject_user_id: object,
    requester_user_id: object,
    connect_kind: ConnectKind,
    phase: Phase = "admission",
    required: bool = True,
    tool_names: Iterable[str] = (),
    credential_id: object = None,
    definition_key: str | None = None,
    scope: str | None = None,
    owner_notified: bool = False,
) -> dict[str, Any]:
    """One internal requirement; ``fixable_by`` follows the one rule of the format.

    The fixing user is ``subject_user_id`` (credential owner, else run account). When it is
    not the requester the item becomes ``owner_repair``/``notify_owner``.
    """

    subject = _text(subject_user_id)
    fixable_by = "me" if subject is not None and subject == _text(requester_user_id) else "owner"
    names = list(dict.fromkeys(str(name) for name in tool_names))
    connect: dict[str, Any] = {
        "kind": connect_kind,
        "credential_id": _text(credential_id),
        "definition_key": definition_key,
        "scope": scope if reason == "scope_upgrade" else None,
        "owner_notified": False,
        "owner_has_credential": False,
    }
    if fixable_by == "owner" and reason != "transient":
        reason = "owner_repair"
        connect["kind"] = "notify_owner"
        connect["scope"] = None
        connect["owner_notified"] = bool(owner_notified)
        connect["owner_has_credential"] = credential_id is not None
    return {
        "version": VERSION,
        "reason": reason,
        "phase": phase,
        "required": bool(required),
        "resource": {
            "type": resource_type,
            "id": _text(resource_id),
            "name": resource_name,
        },
        "tool_names": names,
        "fixable_by": fixable_by,
        "connect": connect,
        _SUBJECT_KEY: subject,
    }


def from_missing(
    entries: Iterable[Mapping[str, Any]],
    links: Mapping[str, Sequence[str]] | None,
    *,
    requester_user_id: object,
    phase: Phase = "admission",
) -> list[dict[str, Any]]:
    """Requirements for the resolver's missing/unusable bindings.

    Each entry: ``resource_type``, ``resource_id``, ``resource_name``, ``kind``
    (``missing``: no binding or must re-bind; ``expired``: the account's own credential
    of the right definition is not usable), ``subject_user_id``, optional
    ``credential_id``/``definition_key``/``required``/``tool_names``. ``links`` maps a
    resource id to the tool names attached through it.
    """

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        resource_id = str(entry["resource_id"])
        key = (str(entry["resource_type"]), resource_id)
        if key in seen:
            continue
        seen.add(key)
        names = list(entry.get("tool_names") or ()) or list((links or {}).get(resource_id, ()))
        expired = entry.get("kind") == "expired"
        out.append(
            requirement(
                reason="expired" if expired else "missing",
                resource_type=str(entry["resource_type"]),
                resource_id=resource_id,
                resource_name=str(entry.get("resource_name") or ""),
                subject_user_id=entry.get("subject_user_id"),
                requester_user_id=requester_user_id,
                connect_kind=(
                    kind_for_definition(entry.get("definition_key")) if expired else "binding"
                ),
                phase=phase,
                required=bool(entry.get("required", True)),
                tool_names=names,
                credential_id=entry.get("credential_id") if expired else None,
                definition_key=entry.get("definition_key"),
            )
        )
    return out


def from_mcp_auth(
    *,
    server_id: object,
    server_name: str,
    credential_id: object,
    credential_user_id: object,
    definition_key: str | None,
    requester_user_id: object,
    transient: bool = False,
    required: bool = True,
    tool_names: Iterable[str] = (),
    phase: Phase = "admission",
    resource_type: str = "mcp_server",
) -> dict[str, Any] | None:
    """A failed MCP token refresh (``resource_type="tool"``: a built-in tool's, 3-5). A
    company credential (no owner) is not a requirement."""

    if credential_user_id is None and not transient:
        return None
    return requirement(
        reason="transient" if transient else "expired",
        resource_type=resource_type,
        resource_id=server_id,
        resource_name=server_name,
        subject_user_id=credential_user_id,
        requester_user_id=requester_user_id,
        connect_kind="none" if transient else "oauth",
        phase=phase,
        required=required,
        tool_names=tool_names,
        credential_id=credential_id,
        definition_key=definition_key,
    )


def from_subject_mismatch(
    *,
    resource_type: str,
    resource_id: object,
    resource_name: str,
    credential_id: object,
    credential_user_id: object,
    definition_key: str | None,
    requester_user_id: object,
    required: bool = True,
    tool_names: Iterable[str] = (),
    phase: Phase = "admission",
) -> dict[str, Any]:
    """``shared_unusable``: the resource owner's shared credential is not usable."""

    return requirement(
        reason="expired",
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        subject_user_id=credential_user_id,
        requester_user_id=requester_user_id,
        connect_kind=kind_for_definition(definition_key),
        phase=phase,
        required=required,
        tool_names=tool_names,
        credential_id=credential_id,
        definition_key=definition_key,
    )


_GUARD_REASONS: dict[str, Reason] = {"expired": "expired", "scope_upgrade": "scope_upgrade"}


def from_guard_item(
    item: Mapping[str, Any], *, requester_user_id: object, reason: str | None = None
) -> dict[str, Any]:
    """An in-run interrupt item (connection guard, MCP 401, scope step-up).

    The guard already decided ``fixable_by``; a ``me`` item is the requester's own
    connection.
    """

    raw_connect = item.get("connect")
    connect: Mapping[str, Any] = raw_connect if isinstance(raw_connect, Mapping) else {}
    credential_id = item.get("credential_id")
    item_reason = str(item.get("reason") or reason or "auth_needed")
    raw_kind = connect.get("kind")
    kind: ConnectKind = raw_kind if raw_kind in ("oauth", "binding", "api_key") else "binding"
    mapped: Reason = _GUARD_REASONS.get(
        item_reason, "expired" if credential_id is not None and kind != "binding" else "missing"
    )
    scope = connect.get("scope")
    return requirement(
        reason=mapped,
        resource_type=str(item.get("resource_type") or "mcp_server"),
        resource_id=item.get("resource_id"),
        resource_name=str(item.get("resource_name") or ""),
        subject_user_id=None if item.get("fixable_by") == "owner" else requester_user_id,
        requester_user_id=requester_user_id,
        connect_kind=kind,
        phase="in_run",
        tool_names=[str(name) for name in item.get("tool_names") or ()],
        credential_id=credential_id,
        definition_key=item.get("definition_key"),
        scope=scope if isinstance(scope, str) else None,
        owner_notified=bool(connect.get("owner_notified")),
    )


def to_public(
    req: Mapping[str, Any], *, viewer_user_id: object, can_view_config: bool
) -> dict[str, Any]:
    """What a viewer may see of a requirement (same visibility as readiness)."""

    out = copy.deepcopy(dict(req))
    out.pop(LEFT_OUT_BY_KEY, None)
    if _SUBJECT_KEY not in out:
        return out
    subject = out.pop(_SUBJECT_KEY, None)
    connect = dict(out.get("connect") or {})
    resource = dict(out.get("resource") or {})
    viewer = _text(viewer_user_id)
    if out.get("fixable_by") == "me" and (subject is None or subject != viewer):
        out["fixable_by"] = "owner"
        if out.get("reason") != "transient":
            out["reason"] = "owner_repair"
            connect["kind"] = "notify_owner"
            connect["owner_has_credential"] = connect.get("credential_id") is not None
    if out.get("fixable_by") != "me":
        connect["credential_id"] = None
    if out.get("fixable_by") == "owner" or out.get("reason") == "owner_repair":
        connect["credential_id"] = None
        connect["scope"] = None
        if not can_view_config:
            resource.pop("id", None)
            resource = {"type": resource.get("type"), "name": resource.get("name")}
            out["tool_names"] = []
            connect.pop("definition_key", None)
    out["resource"] = resource
    out["connect"] = connect
    return out


def details_of(requirements: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {"requirements": [dict(req) for req in requirements]}


def requirements_of(error: AppError) -> list[dict[str, Any]]:
    details = error.details if isinstance(error.details, Mapping) else {}
    connection = details.get("connection")
    if not isinstance(connection, Mapping):
        return []
    found = connection.get("requirements")
    if not isinstance(found, list):
        return []
    return [dict(req) for req in found if isinstance(req, Mapping)]


def attach(error: AppError, requirements: Sequence[Mapping[str, Any]]) -> AppError:
    """Add ``details.connection`` (internal values) when the card flag is on."""

    if not requirements or not card_enabled():
        return error
    details = dict(error.details or {})
    details["connection"] = details_of(requirements)
    error.details = details
    return error


def publish(error: AppError, *, viewer_user_id: object, can_view_config: bool) -> AppError:
    """Apply ``to_public`` to an error's requirements once, before it leaves the server."""

    if getattr(error, _PUBLIC_MARK, False):
        return error
    found = requirements_of(error)
    if found:
        details = dict(error.details or {})
        details["connection"] = details_of(
            [
                to_public(req, viewer_user_id=viewer_user_id, can_view_config=can_view_config)
                for req in found
            ]
        )
        error.details = details
    setattr(error, _PUBLIC_MARK, True)
    return error


def is_published(error: AppError) -> bool:
    return bool(getattr(error, _PUBLIC_MARK, False))


LEFT_OUT_BY_KEY = "left_out_by"
"""Internal key of a left-out item: the run account that left the link out (a parent's
caller, a fixed-identity child's owner). It stays the same between a run and its resume,
whichever failure the connection shows; ``to_public`` removes it."""

type LeftOut = tuple[str, str, str | None]
"""A left-out link: resource ``(type, id)`` and the run account that left it out."""


def left_out_key(item: Mapping[str, Any]) -> LeftOut | None:
    resource = item.get("resource")
    if not isinstance(resource, Mapping) or not resource.get("type") or not resource.get("id"):
        return None
    return str(resource["type"]), str(resource["id"]), _text(item.get(LEFT_OUT_BY_KEY))


def merged(existing: object, items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``existing`` plus ``items``, one entry per left-out link (a later item replaces it).

    One resource can be left out by two run accounts (a parent's caller and a
    fixed-identity child's owner): both stay, so the caller keeps the button for their
    own."""

    out: dict[object, dict[str, Any]] = {}
    for item in [*(existing if isinstance(existing, list) else []), *items]:
        if not isinstance(item, Mapping):
            continue
        out[left_out_key(item) or id(item)] = dict(item)
    return list(out.values())


def resources_of(items: object) -> frozenset[tuple[str, str]]:
    """``(type, id)`` of the stored requirement items (unknown shapes are ignored)."""
    return frozenset((kind, rid) for kind, rid, _ in left_out_of(items))


def left_out_of(items: object) -> frozenset[LeftOut]:
    """The left-out links of the stored requirement items (unknown shapes are ignored)."""
    found: set[LeftOut] = set()
    for item in items if isinstance(items, list) else ():
        key = left_out_key(item) if isinstance(item, Mapping) else None
        if key is not None:
            found.add(key)
    return frozenset(found)


CONNECTION_KEY = "connection"
"""``run.metadata_json`` key of the connection requirements a failed start needed."""


def connection_error(error: BaseException | None) -> AppError | None:
    """The ``AppError`` carrying connection requirements in ``error``'s cause chain (a
    prepared start wraps the resolver's error)."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, AppError) and requirements_of(error):
            return error
        error = error.__cause__ or error.__context__
    return None


def record_skipped(run: Any, items: Sequence[Mapping[str, Any]]) -> None:
    """Keep a run's skipped optional tools in ``metadata_json["connection_skipped"]``."""

    if not items:
        return
    metadata = dict(run.metadata_json or {})
    metadata[SKIPPED_KEY] = merged(metadata.get(SKIPPED_KEY), items)
    run.metadata_json = metadata


CheckResult = Literal["resolved", "unresolved", "transient"]


@dataclass(frozen=True, slots=True)
class Checked:
    verdict: CheckResult
    found: tuple[dict[str, Any], ...] = ()
    """The requirements the resolver reports for the resource now (internal form); empty
    when resolved, or when the verdict came from a check without a fresh requirement."""


def _scopes(value: object) -> set[str]:
    if isinstance(value, str):
        return set(value.split())
    if isinstance(value, list | tuple):
        return {str(item) for item in value}
    return set()


async def _resource(db: AsyncSession, kind: str, resource_id: uuid.UUID) -> Tool | McpServer | None:
    """The row only: its company and organization are checked by the resolver."""
    from app.models.mcp_server import McpServer
    from app.models.tool import Tool

    if kind == "mcp_server":
        return await db.get(McpServer, resource_id, populate_existing=True)
    return await db.get(Tool, resource_id, populate_existing=True)


async def _skill_resolved(db: AsyncSession, subject: RunSubject, skill_id: uuid.UUID) -> bool:
    """Every required user credential of the skill has a binding of the run account."""
    from app.marketplace.credential_requirements import missing_required_keys
    from app.models.skill import Skill

    skill = await db.get(Skill, skill_id)
    if skill is None:
        return True
    context = replace(subject.context, user_id=subject.account_user_id)
    try:
        return not await missing_required_keys(db, skill=skill, context=context)
    except AppError as error:
        logger.info("skill connection check refused skill_id=%s: %s", skill_id, error.code)
        return False


async def inspect_requirement(
    db: AsyncSession,
    subject: RunSubject,
    req: Mapping[str, Any],
    *,
    decided: frozenset[str] = frozenset(),
    row: Tool | McpServer | None = None,
    tool_names: Sequence[str] = (),
) -> Checked:
    """Check one requirement the way a run start resolves it (2-5).

    The resource resolves as a required link: a binding exists, the MCP OAuth refresh
    succeeds (its result committed in its own session, 1-3) and provider or network
    trouble is ``transient``. The bound credential must also be ``active`` (``auth_needed``
    is not resolved), a ``scope_upgrade`` needs the stored scope to cover the requested
    one, and a skill needs its credential bindings. ``row`` is the resource when the
    caller already loaded it.
    """
    from app.authz.client import AuthzUnavailable
    from app.credentials.run_resolution import RunCredentialResolver
    from app.database_errors import CONNECTION_ERRORS
    from app.models.credential import Credential
    from app.models.mcp_server import McpServer

    resource = req.get("resource")
    resource = resource if isinstance(resource, Mapping) else {}
    kind = resource.get("type")
    try:
        resource_id = uuid.UUID(str(resource.get("id")))
    except ValueError:
        return Checked("unresolved")
    if kind == "skill":
        try:
            resolved = await _skill_resolved(db, subject, resource_id)
        except (AuthzUnavailable, *CONNECTION_ERRORS) as error:
            logger.warning(
                "skill connection check unavailable skill_id=%s: %s",
                resource_id,
                type(error).__name__,
            )
            return Checked("transient")
        return Checked("resolved" if resolved else "unresolved")
    if kind not in ("tool", "mcp_server"):
        return Checked("unresolved")
    if row is None:
        row = await _resource(db, str(kind), resource_id)
        if row is None:
            return Checked("resolved")
    resolver = RunCredentialResolver(db, subject, decided=decided)
    values: Mapping[str, Any] | None = None
    credential_id: uuid.UUID | None = None
    try:
        with card_semantics():
            if isinstance(row, McpServer):
                resolution = await resolver.mcp(row, required=True, tool_names=tool_names)
                if resolution is not None and resolution.resolved is not None:
                    credential_id = resolution.resolved.credential_id
                    values = resolution.credentials
            else:
                resolved_tool = await resolver.tool(row, required=True)
                if resolved_tool is not None:
                    credential_id = resolved_tool.credential_id
                    values = resolved_tool.values.reveal()
            resolver.raise_missing({str(row.id): list(tool_names)})
    except AppError as error:
        found = requirements_of(error)
        if not found:
            logger.info("connection check refused resource_id=%s: %s", row.id, error.code)
            return Checked("unresolved")
        transient = all(item.get("reason") == "transient" for item in found)
        return Checked("transient" if transient else "unresolved", tuple(found))
    except (AuthzUnavailable, *CONNECTION_ERRORS) as error:
        logger.warning(
            "connection check unavailable resource_id=%s: %s", row.id, type(error).__name__
        )
        return Checked("transient")
    if credential_id is not None:
        credential = (
            await db.execute(
                select(Credential.status, Credential.user_id, Credential.definition_key).where(
                    Credential.id == credential_id
                )
            )
        ).first()
        if credential is None or credential.status != "active":
            found = _reconnect(row, credential, credential_id, tool_names, subject)
            return Checked("unresolved", tuple(found))
    if req.get("reason") == "scope_upgrade":
        connect = req.get("connect")
        wanted = _scopes(connect.get("scope") if isinstance(connect, Mapping) else None)
        if not wanted <= _scopes((values or {}).get("scope")):
            return Checked("unresolved")
    return Checked("resolved")


def _reconnect(
    row: Tool | McpServer,
    credential: Any,
    credential_id: uuid.UUID,
    tool_names: Sequence[str],
    subject: RunSubject,
) -> list[dict[str, Any]]:
    """The requirement for a bound credential that is not ``active``: an expired
    connection of its owner (a company MCP credential has no one to reconnect it)."""
    from app.models.mcp_server import McpServer

    if credential is None:
        return []
    if isinstance(row, McpServer):
        item = from_mcp_auth(
            server_id=row.id,
            server_name=row.name,
            credential_id=credential_id,
            credential_user_id=credential.user_id,
            definition_key=credential.definition_key,
            requester_user_id=subject.context.user_id,
            tool_names=tool_names,
        )
        return [item] if item is not None else []
    return from_missing(
        [
            {
                "resource_type": "tool",
                "resource_id": row.id,
                "resource_name": row.name,
                "kind": "expired",
                "subject_user_id": credential.user_id,
                "credential_id": credential_id,
                "definition_key": credential.definition_key,
                "tool_names": list(tool_names) or [row.name],
            }
        ],
        None,
        requester_user_id=subject.context.user_id,
    )


__all__ = [
    "CONNECTION_KEY",
    "CheckResult",
    "Checked",
    "LEFT_OUT_BY_KEY",
    "SKIPPED_KEY",
    "LeftOut",
    "VERSION",
    "attach",
    "card_semantics",
    "connection_error",
    "card_enabled",
    "details_of",
    "from_guard_item",
    "from_mcp_auth",
    "from_missing",
    "from_subject_mismatch",
    "inspect_requirement",
    "is_published",
    "kind_for_definition",
    "merged",
    "publish",
    "record_skipped",
    "left_out_key",
    "left_out_of",
    "resources_of",
    "requirement",
    "requirements_of",
    "to_public",
    "WAITABLE",
    "wait_enabled",
    "waitable",
]
