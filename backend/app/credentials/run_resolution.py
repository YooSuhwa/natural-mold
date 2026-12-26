"""Run-time credential resolution for tools and MCP servers (plan 11.1, 11.3; F-05).

* ``shared`` (and ``none``/legacy rows carrying a ``credential_id``): the resource's own
  credential, which must belong to the resource owner; the 11.1 decision subject needs
  resource ``can_use`` (skipped when the run's account owns the resource).
* ``per_user``: the run account's ``resource_credential_bindings`` row — the caller for
  caller-identity runs, the agent owner for fixed runs. The binding may outlive grants
  or membership, so every run re-checks resource ``can_use``, the account's active
  membership (when it is not the requester) and credential ``can_use`` (when the account
  does not own it) and fails closed. Missing/unusable connections are collected and
  raised once as ``credential_binding_required`` with the resource ids. Member exit
  already removes the leaver's grants (D18); the membership/``can_use`` re-checks are
  defense in depth for bindings that outlive them. Only ``active`` (and
  ``auth_needed``, which still goes through the existing refresh) credentials resolve.
* Platform rows (system tools/servers) keep the account-owned credential rule.

Values are opened through ``credentials.boundary`` only and live in this resolver (one
``build_tools_config`` call), never on a global cache.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.connection_pins import profile_for
from app.authz.credential_binding_scope import account_bindings, binding_of, selected_binding
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext, active_memberships
from app.authz.principal import Principal
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.run_decisions import require_decided
from app.authz.runtime import runtime_authz
from app.authz.service import AuthzService
from app.authz.service_types import Verdict
from app.credentials import connection_requirements as requirements
from app.credentials.boundary import ResolvedCredential, SecretValues, has_expired, open_values
from app.credentials.company_use import company_credential_usable, is_company_credential
from app.credentials.oauth_refresh import (
    ResolvedOAuthCredential,
    needs_refresh,
    refreshable,
    resolve_oauth_credential,
)
from app.credentials.run_subject import RunSubject
from app.error_codes import mcp_server_not_found, tool_not_found
from app.exceptions import AppError, ValidationError
from app.mcp.auth import connection_headers, resolve_mcp_auth
from app.mcp.client import build_headers
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.organization import Organization
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.tool import Tool

logger = logging.getLogger(__name__)
Resource = Tool | McpServer
_UNREPAIRABLE_CODE = "MCP_CREDENTIAL_AUTH_NEEDED"
_REFUSED_AS_STORED = "the last refresh was refused (preview, not refreshed)"
_STRICT: ContextVar[frozenset[requirements.LeftOut] | None] = ContextVar(
    "connections_strict", default=None
)


@contextmanager
def connections_strict(left_out: Iterable[requirements.LeftOut] | None) -> Iterator[None]:
    """Inside the block, only the links in ``left_out`` (resource and the run account that
    left it out) may still be left out; every other optional link resolves as required.
    ``None`` changes nothing.

    A resume continues calls planned with the run's first tool list: a link the first run
    already left out stays out, but a link it had must not silently disappear (an approved
    call would hit an unknown tool), so its broken connection fails the resume as before.
    """
    token = _STRICT.set(None if left_out is None else frozenset(left_out))
    try:
        yield
    finally:
        _STRICT.reset(token)


_COLLECTED: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "connections_collected", default=None
)
_AS_STORED: ContextVar[Literal["refresh", "as_stored", "stored_on_failure", "unrefreshed"]] = (
    ContextVar("credentials_as_stored", default="refresh")
)


@contextmanager
def connections_collected(collected: list[dict[str, Any]] | None) -> Iterator[None]:
    """Inside the block a required link whose connection the run can wait for (missing,
    expired, owner repair) is left out and its requirement appended to ``collected``
    instead of failing the start (2-2 collect mode). Transient trouble and every other
    refusal still raise. ``None`` changes nothing."""
    token = _COLLECTED.set(collected)
    try:
        yield
    finally:
        _COLLECTED.reset(token)


def collect_waitable(found: Sequence[Mapping[str, Any]]) -> bool:
    """In collect mode, add ``found`` to the start's requirements when the start can wait
    for all of them (``True``), so the caller leaves those resources out instead of failing
    the start. Outside collect mode, or for a requirement it cannot wait for, nothing is
    added (``False``)."""
    collected = _COLLECTED.get()
    if collected is None or not requirements.waitable(found):
        return False
    seen = {_collected_key(item) for item in collected}
    for req in found:
        item = dict(req)
        if _collected_key(item) not in seen:
            seen.add(_collected_key(item))
            collected.append(item)
    return True


@contextmanager
def credentials_as_stored() -> Iterator[None]:
    """Inside the block a tool's expired OAuth token is used as stored, not refreshed
    before the run (3-5).

    A recovery generation of a run pinned with digest version 1 resolves the run's
    configuration again and must find what the first generation pinned (that digest covers
    the credential values); a refresh there would only stop it with
    ``recovery_policy_changed``. A Room run's takeover reads them as stored too: a refused
    refresh would leave the connection ``auth_needed``, and the room guard then refuses the
    next model call (``room_not_found``) without a card, even when the run never calls that
    tool.
    """
    token = _AS_STORED.set("as_stored")
    try:
        yield
    finally:
        _AS_STORED.reset(token)


@contextmanager
def credentials_refreshed_or_as_stored() -> Iterator[None]:
    """Inside the block a tool's expired OAuth token is refreshed before the run as usual
    (3-5), but a refresh that fails (provider trouble or a refusal) leaves the token as
    stored instead of failing the resolution.

    A recovery generation of a run pinned by connection revision (version 2) keeps its pin
    across the refresh, so it sends with a usable token; when the refresh fails it goes on
    as a takeover did before, and the tool's own 401 handling answers the call.
    """
    token = _AS_STORED.set("stored_on_failure")
    try:
        yield
    finally:
        _AS_STORED.reset(token)


@contextmanager
def credentials_unrefreshed() -> Iterator[None]:
    """Inside the block no OAuth token is refreshed, a tool's or an MCP server's: each
    connection resolves with its stored values.

    A resume that only cancels the run from its connection card runs no tool, so it must
    neither fail on provider trouble nor rotate a refresh token (S03).
    """
    token = _AS_STORED.set("unrefreshed")
    try:
        yield
    finally:
        _AS_STORED.reset(token)


USABLE_STATUSES = frozenset({"active", "auth_needed"})


CREDENTIAL_POLICY_COLUMNS = load_only(
    Credential.id,
    Credential.user_id,
    Credential.org_id,
    Credential.tenant_id,
    Credential.is_system,
    Credential.status,
    Credential.definition_key,
    Credential.scope,
    Credential.updated_at,
    Credential.connection_kept_at,
    Credential.allowed_hosts,
    raiseload=True,
)


MismatchReason = Literal["shared_unusable", "identity", "company", "room_scope", "not_found"]


def subject_mismatch(
    *, reason: MismatchReason, connection: dict[str, Any] | None = None
) -> ValidationError:
    """``CREDENTIAL_SUBJECT_MISMATCH``; only ``shared_unusable`` is a connection requirement
    (the public message never changes)."""
    error = ValidationError(
        "CREDENTIAL_SUBJECT_MISMATCH", "credential is not available for this agent run identity"
    )
    if reason == "shared_unusable" and connection is not None:
        requirements.attach(error, [connection])
    return error


def _platform(row: Resource) -> bool:
    return bool(row.is_system) and row.org_id is None and row.tenant_id is None


@dataclass(frozen=True, slots=True)
class McpResolution:
    resolved: ResolvedCredential | None
    credentials: dict[str, Any] | None
    headers: dict[str, str]


class RunCredentialResolver:
    """``preview`` (with ``read_only``, the tool information preview 4-4): an optional link
    whose connection a run would find missing or unusable as stored is left out as the run
    leaves it out, still without refreshing a token or failing for any connection. An MCP
    server gets the headers a run sends (``connection_headers``) from the stored values: a
    run groups tools into connections by them, so the preview names the tools as it does."""

    def __init__(
        self,
        db: AsyncSession | None,
        subject: RunSubject,
        authz: AuthzService | None = None,
        *,
        decided: frozenset[str] = frozenset(),
        preview: bool = False,
    ) -> None:
        self.db, self.subject = db, subject
        self.decided = decided
        self.authz = authz or runtime_authz()
        self.read_only = subject.read_only or db is None
        self.preview = preview and self.read_only
        self._checking = False
        self.missing: list[dict[str, str]] = []
        self.connection_missing: list[dict[str, Any]] = []
        self.skipped: list[dict[str, Any]] = []
        self._skipped: set[tuple[str, uuid.UUID]] = set()
        self._profiles: dict[tuple[str, uuid.UUID], uuid.UUID] = {}
        self._opened: dict[uuid.UUID, dict[str, Any] | None] = {}
        self._refreshes: dict[uuid.UUID, ResolvedOAuthCredential] = {}
        self._servers: dict[uuid.UUID, McpResolution | None] = {}

    def skipped_resource(self, kind: str, resource_id: uuid.UUID) -> bool:
        """Whether an optional ``kind`` (``tool``/``mcp_server``) was left out."""
        return (kind, resource_id) in self._skipped

    def _may_skip(self, required: bool, kind: str, resource_id: uuid.UUID) -> bool:
        if required or (self.read_only and not self.preview):
            return False
        allowed = _STRICT.get()
        if allowed is None:
            return requirements.card_enabled()
        return (kind, str(resource_id), self._account()) in allowed

    def _account(self) -> str:
        return str(self.subject.account_user_id)

    async def _optional[T](
        self,
        kind: str,
        row: Resource,
        tool_names: Sequence[str],
        resolve: Callable[[], Awaitable[T]],
    ) -> T | None:
        """Run ``resolve`` for an optional link: a missing or broken connection leaves the
        link out (``None``) and records its requirement instead of failing the run."""
        missing, connection_missing = len(self.missing), len(self.connection_missing)
        self._checking = self.preview
        try:
            with requirements.uncounted():
                result = await resolve()
        except AppError as error:
            found = requirements.requirements_of(error)
            if not found and error.code != _UNREPAIRABLE_CODE:
                raise
            logger.info("optional %s %s left out: %s", kind, row.id, error.code)
            if not found:
                found = [self._unrepairable(kind, row)]
            self._skip(kind, row.id, found, tool_names)
            return None
        finally:
            self._checking = False
        if len(self.missing) == missing:
            return result
        entries = self.connection_missing[connection_missing:]
        found = requirements.from_missing(
            entries,
            {str(row.id): list(tool_names)},
            requester_user_id=self.subject.context.user_id,
        )
        del self.missing[missing:]
        del self.connection_missing[connection_missing:]
        self._skip(kind, row.id, found, tool_names)
        return None

    def _collecting(self) -> list[dict[str, Any]] | None:
        return None if self.read_only else _COLLECTED.get()

    async def _collect[T](
        self,
        kind: str,
        row: Resource,
        tool_names: Sequence[str],
        resolve: Callable[[], Awaitable[T]],
        collected: list[dict[str, Any]],
    ) -> T | None:
        """Run ``resolve`` for a required link in collect mode: a connection the run can
        wait for leaves the link out (``None``) and adds its requirement to ``collected``;
        anything else fails as before."""
        missing, connection_missing = len(self.missing), len(self.connection_missing)
        try:
            with requirements.uncounted():
                result = await resolve()
        except AppError as error:
            found = requirements.requirements_of(error)
            if not requirements.waitable(found):
                requirements.count(found)
                raise
            self._gather(kind, row.id, found, tool_names, collected)
            return None
        if len(self.missing) == missing:
            return result
        found = requirements.from_missing(
            self.connection_missing[connection_missing:],
            {str(row.id): list(tool_names)},
            requester_user_id=self.subject.context.user_id,
        )
        if not requirements.waitable(found):
            return result
        del self.missing[missing:]
        del self.connection_missing[connection_missing:]
        self._gather(kind, row.id, found, tool_names, collected)
        return None

    def _gather(
        self,
        kind: str,
        resource_id: uuid.UUID,
        found: Sequence[Mapping[str, Any]],
        tool_names: Sequence[str],
        collected: list[dict[str, Any]],
    ) -> None:
        """One entry per resource and fixing user, whichever agent of the run needs it."""
        self._skipped.add((kind, resource_id))
        seen = {_collected_key(item) for item in collected}
        for req in found:
            item = dict(req)
            if not item.get("tool_names"):
                item["tool_names"] = list(dict.fromkeys(tool_names))
            if _collected_key(item) not in seen:
                seen.add(_collected_key(item))
                collected.append(item)

    def _unrepairable(self, kind: str, row: Resource) -> dict[str, Any]:
        """A left-out link no one can reconnect from a card (a company credential): the
        answer still says it ran without it, with no button."""
        item = requirements.requirement(
            reason="owner_repair",
            resource_type=kind,
            resource_id=row.id,
            resource_name=str(_loaded(row, "name") or ""),
            subject_user_id=None,
            requester_user_id=self.subject.context.user_id,
            connect_kind="none",
            credential_id=row.credential_id,
        )
        item["connect"]["kind"] = "none"
        return item

    def _skip(
        self,
        kind: str,
        resource_id: uuid.UUID,
        found: Sequence[Mapping[str, Any]],
        tool_names: Sequence[str],
    ) -> None:
        self._skipped.add((kind, resource_id))
        for req in found:
            item = {**req, "required": False, requirements.LEFT_OUT_BY_KEY: self._account()}
            if not item.get("tool_names"):
                item["tool_names"] = list(dict.fromkeys(tool_names))
            self.skipped.append(item)

    async def require_resource(self, row: Resource, kind: str, not_found: AppError) -> None:
        """The 11.1 subject's ``can_use`` on a resource the run account does not own."""
        ctx = self.subject.context
        if _platform(row):
            return
        if (row.org_id, row.tenant_id) != (ctx.org_id, ctx.tenant_id):
            raise not_found
        if row.user_id == self.subject.account_user_id or self.read_only:
            return
        if f"{kind}:{row.id}" in self.decided:
            return
        await self._require(self.subject.principal, f"{kind}:{row.id}", row.org_id, not_found)

    async def _require(
        self, principal: Principal, obj: str, org_id: uuid.UUID | None, not_found: AppError
    ) -> None:
        await require_decided(
            self.authz,
            principal,
            "can_use",
            obj,
            min_visible="can_use",
            resource_org_id=org_id,
            legacy=Verdict.NOT_FOUND,
            not_found=not_found,
        )

    async def _shared(self, row: Resource, *, metadata_only: bool = False) -> Credential | None:
        if row.credential_id is None:
            return None
        if metadata_only and self.db is not None:
            credential = await self.db.get(
                Credential,
                row.credential_id,
                options=[CREDENTIAL_POLICY_COLUMNS],
                populate_existing=True,
            )
        elif "credential" not in inspect(row).unloaded:
            credential = row.credential
        elif self.db is not None:
            credential = await self.db.get(Credential, row.credential_id)
        else:
            return None
        if credential is None:
            raise subject_mismatch(reason="not_found")
        ctx = self.subject.context
        if is_company_credential(credential, ctx.tenant_id):
            return await self._company(credential)
        owner = self.subject.account_user_id if _platform(row) else row.user_id
        if credential.is_system or (
            credential.user_id,
            credential.org_id,
            credential.tenant_id,
        ) != (
            owner,
            ctx.org_id,
            ctx.tenant_id,
        ):
            raise subject_mismatch(reason="identity")
        if credential.status not in USABLE_STATUSES and (not self.read_only or self._checking):
            raise subject_mismatch(
                reason="shared_unusable",
                connection=(
                    requirements.from_subject_mismatch(
                        resource_type=_kind_of(row),
                        resource_id=row.id,
                        resource_name=_loaded(row, "name") or "",
                        credential_id=credential.id,
                        credential_user_id=credential.user_id,
                        definition_key=credential.definition_key,
                        requester_user_id=self.subject.context.user_id,
                    )
                    if requirements.card_enabled()
                    else None
                ),
            )
        return credential

    async def _company(self, credential: Credential) -> Credential:
        """A shared company credential reaches the run only through its organization."""
        if self.read_only:
            return credential
        ctx = self.subject.context
        if self.db is None or not await company_credential_usable(
            self.db,
            credential,
            user_id=self.subject.account_user_id,
            org_id=ctx.org_id,
            tenant_id=ctx.tenant_id,
            run_source=self.subject.principal.run_source,
            authz=self.authz,
        ):
            raise subject_mismatch(reason="company")
        return credential

    def selected_profile(self, kind: str, resource_id: uuid.UUID) -> uuid.UUID | None:
        return self._profiles.get((kind, resource_id))

    async def bound(
        self, row: Resource, kind: str, *, metadata_only: bool = False
    ) -> Credential | None:
        if self.db is None:
            return None
        ctx, account = self.subject.context, self.subject.account_user_id
        query = (
            select(Credential, Binding.profile_id)
            .join(Binding, Binding.credential_id == Credential.id)
            .where(
                account_bindings(ctx, account),
                binding_of(kind, row.id),
                selected_binding(self._profiles.get((kind, row.id)) or profile_for(kind, row.id)),
            )
        )
        if metadata_only:
            query = query.options(CREDENTIAL_POLICY_COLUMNS).execution_options(
                populate_existing=True
            )
        selected = (await self.db.execute(query)).one_or_none()
        if selected is None:
            return self._missing(kind, row, "missing")
        credential, profile_id = selected
        if profile_id:
            self._profiles[kind, row.id] = profile_id
        if self.read_only and not self._checking:
            return credential
        problem = await self._unusable(credential, row)
        if problem is None:
            return credential
        return self._missing(kind, row, "unusable", credential if problem == "expired" else None)

    def _missing(
        self, kind: str, row: Resource, reason: str, expired: Credential | None = None
    ) -> None:
        """``reason`` is the public ``details.resources`` value; ``expired`` is the account's
        own credential of the right definition that is not usable (reconnect it), anything
        else must be re-bound."""
        self.missing.append({"resource_type": kind, "resource_id": str(row.id), "reason": reason})
        if not requirements.card_enabled():
            return
        name = _loaded(row, "name") or ""
        self.connection_missing.append(
            {
                "resource_type": kind,
                "resource_id": str(row.id),
                "resource_name": name,
                "kind": "expired" if expired is not None else "missing",
                "subject_user_id": (
                    expired.user_id if expired is not None else self.subject.account_user_id
                ),
                "credential_id": expired.id if expired is not None else None,
                "definition_key": (
                    expired.definition_key
                    if expired is not None
                    else _loaded(row, "credential_definition_key")
                ),
                "tool_names": [name] if kind == "tool" and name else [],
            }
        )

    async def _unusable(
        self, credential: Credential, row: Resource
    ) -> Literal["expired", "rebind"] | None:
        """``None`` when usable; ``expired`` when only the credential's state blocks it."""
        ctx, account = self.subject.context, self.subject.account_user_id
        if (
            credential.is_system
            or (credential.org_id, credential.tenant_id) != (ctx.org_id, ctx.tenant_id)
            or credential.definition_key != row.credential_definition_key
        ):
            return "rebind"
        if account != ctx.user_id and self.db is not None:
            member = await self.db.scalar(
                active_memberships(account).where(Organization.id == ctx.org_id).limit(1)
            )
            if member is None:
                return "rebind"
        if credential.status not in USABLE_STATUSES:
            return "expired" if credential.user_id == account else "rebind"
        if credential.user_id == account:
            return None
        principal = Principal(
            "user", account, ctx.org_id, run_source=self.subject.principal.run_source
        )
        try:
            obj = f"credential:{credential.id}"
            await self._require(principal, obj, credential.org_id, authorization_error("not_found"))
        except AppError as denied:
            if denied.status in (403, 404):
                return "rebind"
            raise
        return None

    async def _open(self, credential: Credential) -> dict[str, Any] | None:
        from app.authz.room_execution_context import RoomExecutionContext

        context = self.subject.context
        if isinstance(context, RoomExecutionContext):
            allowed = context.allowed_connections
            if allowed is not None and credential.id not in allowed:
                raise subject_mismatch(reason="room_scope")
        if credential.id not in self._opened:
            try:
                self._opened[credential.id] = await (
                    open_values(credential, "redaction")
                    if self.read_only
                    else open_values(credential, "run")
                )
            except AppError:
                raise
            except Exception:
                logger.exception("credential decryption failed for credential %s", credential.id)
                self._opened[credential.id] = None
        return self._opened[credential.id]

    async def credential_for(
        self, row: Resource, kind: str, *, metadata_only: bool = False
    ) -> Credential | None:
        """Resolve the authorized binding row without opening or refreshing its secret."""
        if row.credential_mode == "per_user":
            return await self.bound(row, kind, metadata_only=metadata_only)
        return await self._shared(row, metadata_only=metadata_only)

    async def _run_credential(
        self, row: Resource, kind: str, *, optional: bool
    ) -> Credential | None:
        credential = await self.credential_for(row, kind)
        if (
            credential is not None
            and (optional or self._collecting() is not None)
            and has_expired(credential)
        ):
            if is_company_credential(credential, self.subject.context.tenant_id):
                raise self._auth_needed(row, credential, "credential_expired")
            return self._missing(kind, row, "unusable", credential)
        return credential

    def _resolved(
        self, credential: Credential, row: Resource, kind: str, values: dict[str, Any] | None
    ) -> ResolvedCredential:
        mode = "per_user" if row.credential_mode == "per_user" else "shared"
        return ResolvedCredential(
            credential_id=credential.id,
            profile_id=self.selected_profile(kind, row.id),
            definition_key=credential.definition_key,
            mode="system" if _platform(row) and mode == "shared" else mode,
            resource_type=kind,
            resource_id=row.id,
            resource_owner_id=row.user_id,
            credential_subject_id=credential.user_id,
            allowed_hosts=tuple(credential.allowed_hosts or ()),
            values=SecretValues(values),
            revision=(
                credential.connection_revision
                if isinstance(self.subject.context, RoomExecutionContext)
                else None
            ),
            credential_read_at=(
                max(
                    credential.updated_at, credential.connection_kept_at or credential.updated_at
                ).isoformat()
                if kind == "mcp_server"
                else None
            ),
            execution_revision=(
                credential.connection_revision if _loaded(credential, "updated_at") else None
            ),
            connection_revision=(
                credential.connection_revision if refreshable(credential) else None
            ),
        )

    async def tool(self, tool: Tool, *, required: bool = True) -> ResolvedCredential | None:
        """``required=False`` (card flag): a missing or broken connection leaves the tool out
        (``skipped_resource``) instead of failing the run."""
        await self.require_resource(tool, "tool", tool_not_found())
        if self._may_skip(required, "tool", tool.id):
            name = _loaded(tool, "name")
            return await self._optional(
                "tool", tool, [name] if name else [], lambda: self._tool(tool, optional=True)
            )
        if (collected := self._collecting()) is not None:
            name = _loaded(tool, "name")
            return await self._collect(
                "tool", tool, [name] if name else [], lambda: self._tool(tool), collected
            )
        return await self._tool(tool)

    async def _tool(self, tool: Tool, *, optional: bool = False) -> ResolvedCredential | None:
        credential = await self._run_credential(tool, "tool", optional=optional)
        if credential is None:
            return None
        values = await self._open(credential)
        if self._refused_as_stored(credential, values):
            if is_company_credential(credential, self.subject.context.tenant_id):
                raise self._auth_needed(tool, credential, _REFUSED_AS_STORED)
            return self._missing("tool", tool, "unusable", credential)
        if (
            values is not None
            and self.db is not None
            and not self.read_only
            and requirements.card_enabled()
            and _AS_STORED.get() not in ("as_stored", "unrefreshed")
            and needs_refresh(credential, values)
        ):
            stored = values if _AS_STORED.get() == "stored_on_failure" else None
            values = await self._refreshed(self.db, tool, credential, stored)
            if values is None:
                return None
        return self._resolved(credential, tool, "tool", values)

    def _refused_as_stored(self, credential: Credential, values: dict[str, Any] | None) -> bool:
        """``preview``: an optional link's expired token whose last refresh the provider
        refused (``auth_needed``). A run refreshes it again and is refused again, so the
        preview leaves the link out as that run does, without asking the provider."""
        return (
            self._checking
            and values is not None
            and credential.status == "auth_needed"
            and needs_refresh(credential, values)
        )

    async def _refreshed(
        self,
        db: AsyncSession,
        tool: Tool,
        credential: Credential,
        stored: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """The values after refreshing the expired OAuth token before the run (3-5, card
        flag), once per credential.

        A refusal leaves the credential ``auth_needed`` and the tool's connection
        ``unusable`` (``credential_binding_required``); a company credential, which no one
        reconnects from a card, answers ``MCP_CREDENTIAL_AUTH_NEEDED`` as an MCP server's
        does. Provider trouble is ``CREDENTIAL_TEMPORARILY_UNAVAILABLE``. With ``stored``
        (:func:`credentials_refreshed_or_as_stored`) both answer ``stored`` instead.
        """
        outcome = self._refreshes.get(credential.id)
        if outcome is None:
            outcome = await resolve_oauth_credential(db, credential)
            self._refreshes[credential.id] = outcome
        if stored is not None and outcome.status in ("transient", "auth_needed"):
            logger.info(
                "tool credential refresh failed, using the stored token credential_id=%s: %s",
                credential.id,
                outcome.status,
            )
            return stored
        if outcome.status == "transient":
            raise self._temporarily_unavailable(tool, credential)
        if outcome.status == "credential_not_found":
            raise subject_mismatch(reason="not_found")
        if outcome.values is None:
            if is_company_credential(credential, self.subject.context.tenant_id):
                raise self._auth_needed(tool, credential, outcome.error or "")
            logger.info(
                "tool credential refresh failed credential_id=%s: %s", credential.id, outcome.error
            )
            return self._missing("tool", tool, "unusable", credential)
        self._opened[credential.id] = outcome.values
        return outcome.values

    async def mcp(
        self, server: McpServer, *, required: bool = True, tool_names: Sequence[str] = ()
    ) -> McpResolution | None:
        """``None`` for a server without URL (not emitted by the runtime) or an optional
        server left out. Resolved once per server: its tools share one refresh."""
        if server.id in self._servers:
            return self._servers[server.id]
        if self._may_skip(required, "mcp_server", server.id):
            resolution = await self._optional(
                "mcp_server",
                server,
                tool_names,
                lambda: self._mcp(server, tool_names, optional=True),
            )
        elif (collected := self._collecting()) is not None:
            resolution = await self._collect(
                "mcp_server",
                server,
                tool_names,
                lambda: self._mcp(server, tool_names),
                collected,
            )
        else:
            resolution = await self._mcp(server, tool_names)
        self._servers[server.id] = resolution
        return resolution

    async def _mcp(
        self, server: McpServer, tool_names: Sequence[str], *, optional: bool = False
    ) -> McpResolution | None:
        await self.require_resource(server, "mcp_server", mcp_server_not_found())
        if not server.url or server.transport not in {"streamable_http", "sse"}:
            if server.credential_mode != "per_user":
                await self._shared(server)
            return None
        credential = await self._run_credential(server, "mcp_server", optional=optional)
        static = dict(server.headers or {})
        if credential is None:
            return McpResolution(None, None, static)
        if self.read_only or self.db is None:
            values = await self._open(credential)
            if self._refused_as_stored(credential, values):
                raise self._auth_needed(server, credential, _REFUSED_AS_STORED, tool_names)
            headers = (
                connection_headers(credential.definition_key, static, values)
                if self.preview and values is not None
                else build_headers(static, values)
            )
        elif _AS_STORED.get() == "unrefreshed":
            values = await self._open(credential)
            headers = connection_headers(credential.definition_key, static, values or {})
        else:
            auth = await resolve_mcp_auth(
                self.db,
                credential_id=credential.id,
                user_id=credential.user_id,
                static_headers=static,
            )
            if auth.status == "transient" and requirements.card_enabled():
                raise self._temporarily_unavailable(server, credential, tool_names)
            if auth.error:
                if auth.status == "credential_not_found":
                    raise subject_mismatch(reason="not_found")
                raise self._auth_needed(server, credential, auth.error, tool_names)
            values, headers = auth.credentials, auth.headers
        resolved = self._resolved(credential, server, "mcp_server", values)
        return McpResolution(resolved, values, headers)

    def _auth_needed(
        self, row: Resource, credential: Credential, raw: str, tool_names: Sequence[str] = ()
    ) -> AppError:
        """``MCP_CREDENTIAL_AUTH_NEEDED``. With the card flag the message is the fixed
        sentence and the provider's text stays in the log. ``tool_names``: a server's tools
        the agent uses (a tool names itself)."""
        if not requirements.card_enabled():
            return ValidationError("MCP_CREDENTIAL_AUTH_NEEDED", raw)
        logger.info("mcp credential refresh failed credential_id=%s: %s", credential.id, raw)
        name = _loaded(row, "name") or ""
        message = (
            f"{name} 계정 연결이 만료됐어요."
            if credential.user_id is not None
            else f"{name} 회사 계정 연결을 쓸 수 없어요. 관리자에게 알려 주세요."
        )
        error = ValidationError("MCP_CREDENTIAL_AUTH_NEEDED", message)
        kind = _kind_of(row)
        req = requirements.from_mcp_auth(
            server_id=row.id,
            server_name=name,
            credential_id=credential.id,
            credential_user_id=credential.user_id,
            definition_key=credential.definition_key,
            requester_user_id=self.subject.context.user_id,
            tool_names=_named(kind, name, tool_names),
            resource_type=kind,
        )
        return requirements.attach(error, [req] if req is not None else [])

    def _temporarily_unavailable(
        self, row: Resource, credential: Credential, tool_names: Sequence[str] = ()
    ) -> AppError:
        """``CREDENTIAL_TEMPORARILY_UNAVAILABLE`` (503): the refresh hit provider/network
        trouble and the credential was left as it was. Without the card flag an MCP
        server keeps answering the old 422 ``MCP_CREDENTIAL_AUTH_NEEDED``."""
        name = _loaded(row, "name") or ""
        error = AppError(
            "CREDENTIAL_TEMPORARILY_UNAVAILABLE", f"{name}에 잠시 연결할 수 없어요.", 503
        )
        kind = _kind_of(row)
        req = requirements.from_mcp_auth(
            server_id=row.id,
            server_name=name,
            credential_id=credential.id,
            credential_user_id=credential.user_id,
            definition_key=credential.definition_key,
            requester_user_id=self.subject.context.user_id,
            transient=True,
            tool_names=_named(kind, name, tool_names),
            resource_type=kind,
        )
        return requirements.attach(error, [req] if req is not None else [])

    def raise_missing(self, links: dict[str, list[str]] | None = None) -> None:
        """``links``: resource id → tool names attached through it (for the requirement).
        Optional links were already left out (``skipped``): what is left is required."""
        if self.missing and not self.read_only:
            error = authorization_error("credential_binding_required", {"resources": self.missing})
            raise requirements.attach(
                error,
                requirements.from_missing(
                    self.connection_missing,
                    links,
                    requester_user_id=self.subject.context.user_id,
                ),
            )


def _loaded(row: object, attr: str) -> Any:
    """The attribute if the ORM row already holds it, without triggering a lazy load."""
    return vars(row).get(attr) if hasattr(row, "__dict__") else getattr(row, attr, None)


def _kind_of(row: Resource) -> str:
    return "mcp_server" if isinstance(row, McpServer) else "tool"


def _named(kind: str, name: str, tool_names: Sequence[str]) -> Sequence[str]:
    """A requirement's ``tool_names``: a tool's own name, a server's tools the agent uses."""
    if kind == "tool":
        return [name] if name else ()
    return tool_names


def _collected_key(item: Mapping[str, Any]) -> tuple[object, object, object]:
    resource = item.get("resource")
    resource = resource if isinstance(resource, Mapping) else {}
    return resource.get("type"), resource.get("id"), item.get("subject_user_id")


async def profile_headers(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, profile_id: uuid.UUID
) -> dict[str, str] | None:
    """Resolve only the selected, active account and apply its declared HTTP headers."""
    from app.authz.credential_binding_scope import my_profiles
    from app.credentials.authenticate import apply_authentication, header_value
    from app.credentials.registry import registry
    from app.credentials.validation import require_credential_use
    from app.exceptions import ConflictError
    from app.models.connection_profile import ConnectionProfile

    row = await db.scalar(
        select(ConnectionProfile)
        .where(
            my_profiles(ctx),
            ConnectionProfile.id == profile_id,
            ConnectionProfile.provider_key == "moldy",
            ConnectionProfile.status == "active",
        )
        .execution_options(populate_existing=True)
    )
    if row is None or row.credential_id is None:
        raise authorization_error("not_found")
    stored = await require_credential_use(
        db, credential_id=row.credential_id, context=ctx, authz=authz
    )
    if stored is None or stored.definition_key != row.definition_key or stored.status != "active":
        raise ConflictError("connection_inactive", "연결 상태를 확인해 주세요.")
    definition = registry.get(stored.definition_key)
    if definition is None or "personal" not in definition.scopes:
        raise authorization_error("not_found")
    if definition.pre_authentication is not None:
        values = (await resolve_oauth_credential(db, stored)).values
        if values is None:
            raise ConflictError("connection_inactive", "다시 로그인해 주세요.")
    else:
        values = await open_values(stored, "run")
    headers = apply_authentication(definition.authenticate, {}, values).get("headers", {})
    if not headers and values.get("access_token"):
        headers = {"Authorization": "Bearer " + header_value(values["access_token"])}
    return headers or None


__all__ = [
    "profile_headers",
    "McpResolution",
    "RunCredentialResolver",
    "collect_waitable",
    "connections_collected",
    "connections_strict",
    "credentials_as_stored",
    "credentials_refreshed_or_as_stored",
    "credentials_unrefreshed",
    "subject_mismatch",
]
