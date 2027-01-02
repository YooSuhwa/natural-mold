"""Fresh authority for one v1 boundary. Never pass a prepared lease as proof."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_execution_scope import AgentExecutionTarget, require_executable_agent_tree
from app.authz.execution_lock_cursor import ExecutionProofError
from app.authz.execution_pins import (
    CONNECTED,
    CredentialPin,
    ResourcePin,
    bindings_current,
    definition_pins,
)
from app.authz.lent_tools import key_owner, permitted_lenders
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.reread_rights import still_usable
from app.authz.run_agent_loader import authorize_shared_tree
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.tool_definitions import (
    DefinitionPin,
    function_definitions_current,
    mcp_definitions_current,
)
from app.credentials.company_use import company_credential_usable
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.organization import Organization
from app.services.agent_lifecycle_locks import read_agent_tree


@dataclass(frozen=True, slots=True)
class Pins:
    context: OrgContext
    credentials: tuple[CredentialPin, ...] = ()
    policy_epoch: int | None = None
    approval_until: datetime | None = None
    plan_digest: str | None = None
    approved_digest: str | None = None
    held: bool = False
    files: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Decision:
    code: Literal["allow", "denied", "held", "unsupported", "stale"]
    epoch: int | None = None

    @property
    def allowed(self) -> bool:
        return self.code == "allow"


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def check_access(
    db: AsyncSession,
    participant_id: UUID,
    action: str,
    pinned_refs: Pins,
    *,
    again: bool = False,
    ask_lenders: bool = True,
) -> Decision:
    """``again``: for one who reads again what was written with these pins. The keys, tools and
    skills may have changed since, so only the rights to them are asked for.

    ``ask_lenders=False`` is for a caller that already holds locks: whether a lent tool is
    still permitted is then left to the run's next model or tool call, which asks."""
    pins = pinned_refs
    ctx = pins.context
    if action not in {"read", "send", "prepare", "publish", "resume", "connect", "model", "child"}:
        return Decision("unsupported")
    pair = (
        await db.execute(
            select(Participant, ExecutionRequest)
            .join(ExecutionRequest, Participant.request_id == ExecutionRequest.request_id)
            .where(
                Participant.participant_id == participant_id,
                Participant.tenant_id == ctx.tenant_id,
                Participant.org_id == ctx.org_id,
                Participant.caller_user_id == ctx.user_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not pair:
        return Decision("denied")
    actor, req = pair
    if not actor.run_id or not req.conversation_id or not actor.credential_subject_user_id:
        return Decision("unsupported")
    run = await db.get(ConversationRun, actor.run_id, populate_existing=True)
    if (
        not run
        or not run.agent_id
        or run.user_id != ctx.user_id
        or run.conversation_id != req.conversation_id
        or run.tenant_id != ctx.tenant_id
        or run.org_id != ctx.org_id
    ):
        return Decision("denied")
    try:
        with fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY") as memo:
            await authorize_shared_tree(await read_agent_tree(db, run.agent_id), ctx)
            lent = [] if again else definition_pins(pins.credentials)
            lenders = await permitted_lenders(db, ctx, actor, lent, ask=ask_lenders)
            memo.seal()
            proof = await acquire_execution_proof(
                db, ctx, root_agent_id=run.agent_id, conversation_ids=(run.conversation_id,)
            )
            if (
                proof.archived_bypass
                or actor.actor_agent_id not in proof.agent_ids
                or not proof.covers_conversation(run.conversation_id)
            ):
                return Decision("denied")
            await require_executable_agent_tree(
                db, AgentExecutionTarget(run.agent_id, ctx, run=True)
            )
    except AppError as exc:
        return Decision("held" if exc.status >= 500 else "denied")
    except ExecutionProofError:
        return Decision("denied")
    epoch = await db.scalar(select(Organization.authz_epoch).where(Organization.id == ctx.org_id))
    if pins.held:
        return Decision("held")
    if action != "publish" and (
        req.state not in {"running", "waiting"} or utc(req.deadline) <= datetime.now(UTC)
    ):
        return Decision("stale")
    if (
        epoch is None
        or (pins.policy_epoch is not None and epoch != pins.policy_epoch)
        or pins.plan_digest != pins.approved_digest
        or any(not a or a != b for a, b in pins.files)
        or (pins.approval_until and utc(pins.approval_until) <= datetime.now(UTC))
        or actor.policy_version != (run.runtime_policy_hash or str(run.runtime_policy_version))
    ):
        return Decision("stale")
    agent, subject = actor.actor_agent_id, actor.credential_subject_user_id
    if not again:
        refused = await _refused(db, ctx, agent, subject, pins, lenders)
        return refused or Decision("allow", epoch)
    try:
        with fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY"):
            refused = await _refused(db, ctx, agent, subject, pins, lenders, again=True)
    except AppError as exc:
        return Decision("held" if exc.status >= 500 else "denied")
    return refused or Decision("allow", epoch)


async def _refused(
    db: AsyncSession,
    ctx: OrgContext,
    agent: UUID,
    subject: UUID,
    pins: Pins,
    lenders: dict[UUID, UUID],
    *,
    again: bool = False,
) -> Decision | None:
    """Why the tools, the skills and the keys of ``pins`` may not be used."""
    definitions = definition_pins(pins.credentials)
    if again:
        if not await still_usable(db, ctx, agent, subject, definitions):
            return Decision("denied")
    elif not await _definitions_current(db, ctx, subject, agent, definitions):
        return Decision("stale")
    resources = [p for p in pins.credentials if isinstance(p, ResourcePin)]
    if not await bindings_current(db, ctx, subject, resources, again=again):
        return Decision("denied")
    credentials: set[tuple[UUID, str, UUID | None]] = {
        (p.credential_id, p.revision, key_owner(p, lenders, subject, again=again))
        for p in resources
    }
    credentials.update((*p, subject) for p in pins.credentials if isinstance(p, tuple))
    if again:
        credentials.update((key, "", subject) for pin in definitions for key in pin.keys or ())
    statuses = CONNECTED if again else ("active",)
    for key, revision, owner in sorted(credentials, key=lambda used: used[:2]):
        row = await db.scalar(
            select(Credential)
            .where(Credential.id == key, Credential.tenant_id == ctx.tenant_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if not row or row.status not in statuses:
            return Decision("denied")
        if not again and row.connection_revision != revision:
            return Decision("stale")
        if row.scope == "tenant":
            if not await company_credential_usable(
                db,
                row,
                user_id=subject,
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                statuses=statuses,
            ):
                return Decision("denied")
        elif (
            row.scope != "personal"
            or (owner is not None and row.user_id != owner)
            or row.org_id != ctx.org_id
        ):
            return Decision("denied")
    return None


async def _definitions_current(
    db: AsyncSession, ctx: OrgContext, subject: UUID, agent: UUID, pins: list[DefinitionPin]
) -> bool:
    from app.authz.skill_execution_pins import current_skill

    kinds: dict[str, list[DefinitionPin]] = {"mcp": [], "skill": [], "tool": []}
    for definition in pins:
        kinds[definition.kind].append(definition)
    if not await mcp_definitions_current(db, ctx, agent, kinds["mcp"]):
        return False
    for skill in sorted(kinds["skill"], key=lambda p: p.resource_id.bytes):
        if not await current_skill(db, ctx, subject, agent, skill):
            return False
    return await function_definitions_current(db, ctx, agent, kinds["tool"])
