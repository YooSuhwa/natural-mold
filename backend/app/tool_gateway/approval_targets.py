"""Server-side identities for the account and destination a person reviews."""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.credential_binding_scope import (
    account_bindings,
    binding_of,
    my_profiles,
    selected_binding,
)
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.credentials.boundary import has_expired
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import Tool
from app.tool_gateway.contracts import ToolCallContext
from app.tools.tiers import TierApproval, builtin_tier, current_approval, visible


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


_BLANKS = dict.fromkeys(map(ord, "\u115f\u1160\u2800\u3164\uffa0"), " ")


def _shown_name(label: str | None) -> str | None:
    """A name its server or author chose, without characters that hide or turn round text."""
    kinds = ((char, unicodedata.category(char)) for char in (label or "").translate(_BLANKS))
    text = "".join(" " if kind == "Cc" else char for char, kind in kinds if kind != "Cf")
    visible = any(unicodedata.category(char)[0] in "LNPS" for char in text)
    return " ".join(text.split()) if visible else None


def public_destination(address: str) -> str | None:
    """Show only the origin. Paths, userinfo, fragments and query strings can carry secrets."""
    try:
        url = urlsplit(address)
        host = url.hostname
        if url.scheme not in {"http", "https"} or not host:
            return None
        if ":" in host:
            host = f"[{host}]"
        port = f":{url.port}" if url.port is not None else ""
        return f"{url.scheme}://{host}{port}"
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class ApprovalTarget:
    resource_key: str
    risk_tier: int
    definition_fingerprint: str | None = None
    destination_fingerprint: str | None = None
    connection_ref: str | None = None
    connection_revision: str | None = None
    account_label: str | None = None
    destination: str | None = None
    tool_label: str | None = None

    def identity(self) -> dict[str, Any]:
        return {
            "resource_key": self.resource_key,
            "risk_tier": self.risk_tier,
            "definition_fingerprint": self.definition_fingerprint,
            "destination_fingerprint": self.destination_fingerprint,
            "connection_ref": self.connection_ref,
            "connection_revision": self.connection_revision,
        }

    def connection_changed(self, ctx: ToolCallContext) -> bool:
        if self.resource_key.startswith("provider:"):
            return (
                not ctx.profile_id
                or self.connection_ref != ctx.profile_id
                or not ctx.connection_revision
                or self.connection_revision != ctx.connection_revision
            )
        if not self.resource_key.startswith(("mcp:", "tool:")):
            return False
        if self.connection_ref != (ctx.profile_id or ctx.credential_id):
            return True
        if ctx.credential_id and ctx.connection_revision:
            return self.connection_revision != _fingerprint(
                f"{ctx.credential_id}:{ctx.connection_revision}"
            )
        return False

    def display(self) -> dict[str, str]:
        fields = {
            "tool_label": self.tool_label,
            "account_label": self.account_label,
            "destination": self.destination,
        }
        return {k: v for k, v in fields.items() if v}


@dataclass(frozen=True, slots=True)
class Subject:
    tenant_id: UUID
    org_id: UUID | None
    user_id: UUID
    credential_subject_user_id: UUID | None = None
    agent_id: UUID | None = None

    @property
    def account_id(self) -> UUID:
        return self.credential_subject_user_id or self.user_id

    def with_account(self, ctx: ToolCallContext | None) -> Subject:
        if not ctx or not ctx.credential_subject_user_id:
            return self
        return replace(
            self,
            credential_subject_user_id=UUID(ctx.credential_subject_user_id),
            agent_id=UUID(ctx.agent_id) if ctx.agent_id else None,
        )

    async def authorized_account(self, db: AsyncSession) -> bool:
        from app.agent_runtime.identity import AGENT_IDENTITY_FIXED, AGENT_IDENTITY_PER_USER
        from app.authz.private_actor import require_private_actor
        from app.models.agent import Agent

        if self.agent_id is None or self.org_id is None:
            return self.account_id == self.user_id
        agent = (
            await db.execute(
                select(Agent.user_id, Agent.identity_mode).where(
                    Agent.id == self.agent_id,
                    Agent.tenant_id == self.tenant_id,
                    Agent.org_id == self.org_id,
                    Agent.archived_at.is_(None),
                    Agent.status == "active",
                )
            )
        ).one_or_none()
        if agent is None:
            return False
        if agent.identity_mode == AGENT_IDENTITY_PER_USER:
            return self.account_id == self.user_id
        if agent.identity_mode != AGENT_IDENTITY_FIXED or self.account_id != agent.user_id:
            return False
        if self.account_id != self.user_id:
            await require_private_actor(
                db, OrgContext(self.org_id, self.tenant_id, self.account_id)
            )
        return True


async def _bound_resource(
    db: AsyncSession, scope: Subject, resource_key: str
) -> Tool | McpServer | None:
    kind, _, item = resource_key.partition(":")
    if kind not in {"mcp", "tool"}:
        return None
    resource_id = UUID(item)
    if kind == "mcp":
        stmt = (
            select(McpServer)
            .join(McpTool, McpTool.server_id == McpServer.id)
            .where(McpTool.id == resource_id, visible(McpServer, scope.tenant_id))
        )
    else:
        stmt = select(Tool).where(Tool.id == resource_id, visible(Tool, scope.tenant_id))
    if scope.org_id is not None:
        model = McpServer if kind == "mcp" else Tool
        stmt = stmt.where(
            or_(
                model.org_id == scope.org_id,
                model.is_system.is_(True) & model.org_id.is_(None),
            )
        )
    return await db.scalar(stmt.execution_options(populate_existing=True))


async def _connection(
    db: AsyncSession, scope: Subject, resource: Tool | McpServer, profile_id: str | None
) -> tuple[str | None, str | None, str | None]:
    if scope.org_id is None:
        return None, None, None
    actor = OrgContext(scope.org_id, scope.tenant_id, scope.user_id)
    credential_id = resource.credential_id
    account = None
    label = None
    if resource.credential_mode == "per_user":
        binding = ResourceCredentialBinding
        kind = "mcp_server" if isinstance(resource, McpServer) else "tool"
        try:
            profile = UUID(profile_id) if profile_id is not None else None
        except ValueError:
            return None, None, None
        row = (
            await db.execute(
                select(binding.credential_id, binding.profile_id).where(
                    account_bindings(actor, scope.account_id),
                    binding_of(kind, resource.id),
                    selected_binding(profile),
                )
            )
        ).one_or_none()
        if row is None:
            return None, None, None
        credential_id, account = row
        if account:
            label = await db.scalar(
                select(ConnectionProfile.label).where(
                    my_profiles(replace(actor, user_id=scope.account_id)),
                    ConnectionProfile.id == account,
                )
            )
    if credential_id is None:
        return None, None, None
    allowed = (
        private_scope_predicate(Credential, replace(actor, user_id=scope.account_id))
        if resource.credential_mode == "per_user"
        else true()
    )
    stmt = select(Credential, allowed).where(
        Credential.id == credential_id,
        or_(
            Credential.tenant_id == scope.tenant_id,
            Credential.tenant_id.is_(None) & Credential.is_system.is_(True),
        ),
    )
    found = (await db.execute(stmt.execution_options(populate_existing=True))).one_or_none()
    if found is None:
        return str(credential_id), None, None
    row, usable = found
    if has_expired(row):
        return None, None, None
    if not usable:
        return str(credential_id), None, None
    revision = _fingerprint(f"{credential_id}:{row.updated_at.isoformat()}")
    return str(account or credential_id), revision, (label or row.name)[:80]


async def current_target(
    db: AsyncSession,
    scope: Subject,
    resource_key: str,
    arguments: Mapping[str, Any],
    *,
    profile_id: str | None = None,
    definition: str | None = None,
    destination: str | None = None,
    call_id: str | None = None,
) -> tuple[ApprovalTarget, TierApproval | None]:
    policy = await current_approval(
        db, scope.tenant_id, resource_key, arguments=arguments, call_id=call_id
    )
    info = policy.info if policy else None
    revision = account = label = address = None
    resource = await _bound_resource(db, scope, resource_key) if info else None
    if resource is None and resource_key.startswith(("mcp:", "tool:")):
        policy = None
    if resource_key.startswith("provider:") and policy:
        from app.tool_gateway.provider_catalog import profile_revision, selected_provider_profile

        selected = (
            await selected_provider_profile(
                db,
                OrgContext(scope.org_id, scope.tenant_id, scope.user_id),
                resource_key,
                profile_id,
            )
            if scope.org_id
            else None
        )
        if selected is None:
            policy = None
        else:
            account = str(selected.id)
            label = selected.label[:80]
            revision = profile_revision(selected)
    if resource:
        if resource.credential_mode == "per_user" and not await scope.authorized_account(db):
            return ApprovalTarget(resource_key, 3), None
        account, revision, label = await _connection(db, scope, resource, profile_id)
        if label and resource.credential_mode == "per_user" and scope.account_id != scope.user_id:
            label = "에이전트 소유자의 연결 계정"
        if isinstance(resource, McpServer):
            address = resource.url
        else:
            params = resource.parameters or {}
            address = str(params.get("api_url") or params.get("url") or "")
    if info:
        definition = (
            _fingerprint(f"{info.tool_fingerprint}:{definition}")
            if definition
            else info.tool_fingerprint
        )
    if address:
        destination = _fingerprint(f"{address}:{destination or ''}")
    return ApprovalTarget(
        resource_key,
        info.effective_tier if info else 3,
        definition,
        destination,
        account,
        revision,
        label,
        public_destination(address) if address else None,
        _shown_name(policy.label)
        if policy and resource_key.startswith(("mcp:", "tool:", "provider:"))
        else None,
    ), policy


def legacy_target(call_name: str) -> ApprovalTarget:
    tier = builtin_tier(call_name)
    return ApprovalTarget(f"builtin:{call_name}"[:120], tier.effective_tier, tier.tool_fingerprint)


async def approval_targets(
    tools: Mapping[str, Any],
    calls: list[Any],
    *,
    namespace: str | None = None,
    expected_resources: Mapping[str, str | None] | None = None,
) -> dict[str, ApprovalTarget]:
    """Snapshot resource and account facts at the approval step, before the card is emitted."""
    from langgraph.config import get_config

    from app.approvals import emergency
    from app.database import SessionTenant, tenant_session
    from app.models.conversation_run import ConversationRun
    from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
    from app.tools.keys import part_named, parts_of, ref_of

    if not calls or not tools:
        return {}
    try:
        config = get_config().get("configurable", {})
    except RuntimeError:
        return {}
    tenant = config.get(CHECKPOINT_TENANT_KEY)
    run_id = config.get("moldy_run_id")
    if not tenant or not run_id:
        return {}
    scope = SessionTenant(UUID(str(tenant)))
    async with tenant_session(scope, maker=emergency.async_session) as db:
        run = (
            await db.execute(
                select(ConversationRun.org_id, ConversationRun.user_id).where(
                    ConversationRun.tenant_id == scope.tenant_id,
                    ConversationRun.id == UUID(str(run_id)),
                )
            )
        ).one_or_none()
        if run is None:
            return {}
        subject = Subject(scope.tenant_id, run.org_id, run.user_id)
        targets = {}
        for call in calls:
            tool = tools.get(call["name"])
            if tool is None or not call.get("id"):
                continue
            args = call.get("args") or {}
            part = part_named(call["name"], args)
            ref = (parts_of(tool).get(part) if part else None) or ref_of(tool)
            descriptor = getattr(tool, "descriptor", None)
            key = descriptor.resource_key if descriptor else ref.key
            if expected_resources and expected_resources.get(call["id"], key) != key:
                continue
            target, _ = await current_target(
                db,
                subject.with_account(getattr(tool, "approval_account", None)),
                key,
                args,
                profile_id=getattr(tool, "approval_profile_id", None),
                definition=descriptor.definition_fingerprint if descriptor else None,
                destination=descriptor.destination_fingerprint if descriptor else None,
            )
            targets[call["id"]] = target
        if namespace is not None:
            from app.approvals.grants import restore_checkpoint_calls

            await restore_checkpoint_calls(
                db, UUID(str(run_id)), scope.tenant_id, namespace, calls, targets
            )
            await db.commit()
        return targets
