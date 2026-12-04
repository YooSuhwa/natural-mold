"""Authorize the participant whose prepared model or tool is about to run in a room."""

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import (
    AgentRunIdentity,
    derive_child_agent_run_identity,
    resolve_agent_run_identity,
)
from app.agent_runtime.room_actor_metadata import load_room_actor_metadata
from app.approvals.emergency import stopped_error
from app.authz import denials
from app.authz.client import AuthzUnavailable
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.private_actor import PrivateResourceActor, private_actor_is_current
from app.authz.revocation_overlay import blocked_objects
from app.authz.room_access import room_not_found
from app.authz.room_agent_scope import live_room_agent_predicate
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.runtime_access_planner import RuntimeAccessPlan, RuntimeAccessPlanner
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.guardrails.policy import tool_risk_from_settings
from app.models.agent import Agent
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.authz import AuthzRevocation
from app.models.conversation_run import ConversationRun
from app.models.emergency_stop import EmergencyStop
from app.models.organization import Tenant
from app.models.room import RoomAgent
from app.models.room_work_execution import RoomAssignmentRun
from app.tools.keys import agent_ref


async def _root_identity(db: AsyncSession, ctx: RoomExecutionContext) -> AgentRunIdentity:
    runtime_name = await db.scalar(
        select(Agent.runtime_name)
        .join(RoomAgent, live_room_agent_predicate())
        .where(
            RoomAgent.id == ctx.room_agent_id,
            RoomAgent.room_id == ctx.room_id,
            RoomAgent.agent_id_snapshot == ctx.agent_id,
            RoomAgent.member_kind == "moldy_agent",
            RoomAgent.remote_ref.is_(None),
            Agent.id == ctx.agent_id,
            private_scope_predicate(
                Agent, OrgContext(ctx.org_id, ctx.tenant_id, ctx.agent_owner_user_id)
            ),
            Agent.identity_mode == ctx.identity_mode,
        )
    )
    if runtime_name is None:
        raise room_not_found()
    identity = resolve_agent_run_identity(
        agent_id=ctx.agent_id,
        agent_owner_user_id=ctx.agent_owner_user_id,
        runtime_name=runtime_name,
        identity_mode=ctx.identity_mode,
        source=ctx.root_source,
        caller_user_id=ctx.human_caller,
    )
    if identity.credential_subject_user_id != ctx.credential_subject_user_id:
        raise room_not_found()
    return identity


async def _require_pins(
    db: AsyncSession, ctx: RoomExecutionContext, root: AgentRunIdentity, actor: AgentRunIdentity
) -> None:
    """A newly linked child cannot inherit authority from an earlier physical run."""
    pin = ConversationRunAgent
    participants = {root.agent_id: root, actor.agent_id: actor}
    rows = await db.execute(
        select(
            pin.agent_id_snapshot,
            pin.role,
            pin.path,
            pin.identity_mode_at_accept,
            pin.resource_owner_user_id,
            pin.credential_subject_user_id,
            pin.on_behalf_of_user_id,
            pin.invoker_type,
        )
        .join(ConversationRun, ConversationRun.id == pin.run_id)
        .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
        .where(
            pin.run_id == ctx.run_id,
            pin.agent_id == pin.agent_id_snapshot,
            pin.agent_id_snapshot.in_(participants),
            ConversationRun.conversation_id == ctx.conversation_id,
            ConversationRun.agent_id == root.agent_id,
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.run_source == ctx.attribution_source,
            ConversationRun.invoker_type == ctx.invoker,
            ConversationRun.resource_owner_user_id == root.agent_owner_user_id,
            ConversationRun.credential_subject_user_id == root.credential_subject_user_id,
            ConversationRun.on_behalf_of_user_id == root.credential_subject_user_id,
            RoomAssignmentRun.assignment_id == ctx.assignment_id,
            RoomAssignmentRun.binding_id == ctx.binding_id,
        )
    )
    actual = {row[0]: tuple(row[1:]) for row in rows.tuples()}
    for agent_id, identity in participants.items():
        is_root = agent_id == root.agent_id
        if actual.get(agent_id) != (
            "root" if is_root else "subagent",
            [] if is_root else [str(root.agent_id), str(agent_id)],
            identity.identity_mode,
            identity.agent_owner_user_id,
            identity.credential_subject_user_id,
            identity.credential_subject_user_id,
            ctx.invoker if is_root else "subagent",
        ):
            raise room_not_found()


async def _require_child(
    db: AsyncSession,
    ctx: RoomExecutionContext,
    root: AgentRunIdentity,
    child: AgentRunIdentity,
    authz: AuthzService,
) -> None:
    active = await db.scalar(
        select(AgentSubAgentLink.sub_agent_id).where(
            AgentSubAgentLink.parent_agent_id == root.agent_id,
            AgentSubAgentLink.sub_agent_id == child.agent_id,
            AgentSubAgentLink.link_status == "active",
        )
    )
    if active is None:
        raise room_not_found()
    if not authz.enforces("agent"):
        if root.agent_owner_user_id != ctx.user_id or child.agent_owner_user_id != ctx.user_id:
            raise room_not_found()
        return

    # The parent delegates under CHAT; the child's own capability decisions use SUBAGENT.
    principal = (
        Principal.for_user(ctx)
        if root.identity_mode == "per_user"
        else Principal(
            "agent",
            root.agent_id,
            ctx.org_id,
            ctx.attribution_source,
            acting_user_id=ctx.human_caller,
        )
    )
    obj = f"agent:{child.agent_id}"
    markers = await db.execute(
        select(AuthzRevocation.scope, AuthzRevocation.subject, AuthzRevocation.object).where(
            AuthzRevocation.org_id == ctx.org_id,
            AuthzRevocation.finalized_at.is_(None),
            or_(
                AuthzRevocation.subject.in_(principal.revocation_subjects()),
                AuthzRevocation.object == obj,
            ),
        )
    )
    if blocked_objects(markers.tuples().all(), principal, (obj,)):
        raise room_not_found()
    try:
        if not await authz.check(
            Principal.for_user(ctx),
            "can_run",
            f"agent:{root.agent_id}",
            consistency="HIGHER_CONSISTENCY",
        ):
            raise room_not_found()
        if root.credential_subject_user_id != child.agent_owner_user_id and not await authz.check(
            principal, "can_run", obj, consistency="HIGHER_CONSISTENCY"
        ):
            raise room_not_found()
    except AuthzUnavailable as error:
        raise denials.authz_unavailable() from error


async def room_actor_access(
    db: AsyncSession,
    context: RoomExecutionContext,
    identity: AgentRunIdentity,
    *,
    clock_approval: bool = False,
) -> RuntimeAccessPlan:
    """Compare a captured actor against current membership, admission and delegated access."""
    if (
        not isinstance(context, RoomExecutionContext)
        or context.access != "execute"
        or identity.caller_user_id != context.human_caller
    ):
        raise room_not_found()
    root = await _root_identity(db, context)
    is_root = root.agent_id == identity.agent_id
    if is_root and root != identity:
        raise room_not_found()
    for user_id in {context.user_id, root.agent_owner_user_id, identity.agent_owner_user_id}:
        member = PrivateResourceActor(user_id, context.org_id, context.tenant_id)
        if not await private_actor_is_current(db, member):
            raise room_not_found()
    if context.run_id is not None:
        await _require_pins(db, context, root, identity)
    authz = current_authz()
    if not is_root:
        await _require_child(db, context, root, identity, authz)

    actor = await load_room_actor_metadata(
        db, context, identity.agent_id, root=is_root, clock_approval=clock_approval
    )
    if actor is None or (actor.user_id, actor.identity_mode, actor.runtime_name) != (
        identity.agent_owner_user_id,
        identity.identity_mode,
        identity.runtime_name,
    ):
        raise room_not_found()
    if not is_root:
        if derive_child_agent_run_identity(root, actor) != identity:
            raise room_not_found()
        settings = await db.scalar(select(Tenant.settings).where(Tenant.id == context.tenant_id))
        policy = await tool_risk_from_settings(db, context.tenant_id, settings)
        if policy and policy.switched_off(agent_ref(actor.id, actor.name)):
            raise room_not_found()
    stops = select(EmergencyStop.id).where(
        EmergencyStop.tenant_id == context.tenant_id,
        EmergencyStop.status == "active",
        or_(
            (EmergencyStop.scope_type == "agent")
            & EmergencyStop.scope_id.in_({root.agent_id, actor.id}),
            (EmergencyStop.scope_type == "user")
            & EmergencyStop.scope_id.in_({root.agent_owner_user_id, actor.user_id}),
        ),
    )
    if await db.scalar(select(stops.exists())):
        raise stopped_error()
    return await RuntimeAccessPlanner(context, identity, authz).plan(actor, root=is_root)
