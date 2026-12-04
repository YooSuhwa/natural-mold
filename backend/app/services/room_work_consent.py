"""Freeze the possible accounts and provider routes for one requester confirmation."""

from collections.abc import Sequence
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    _allows_keyless_dev_model,
    _company_usable,
    _credential_owned_by_subject,
    llm_credential_delegated,
)
from app.agent_runtime.identity import (
    AgentRunIdentity,
    AgentRunSource,
    derive_child_agent_run_identity,
    resolve_agent_run_identity,
)
from app.authz.company_catalog import model_scope
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import require_room_work_actor
from app.authz.scoping import private_scoped
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.credentials.run_resolution import CREDENTIAL_POLICY_COLUMNS, RunCredentialResolver
from app.credentials.run_subject import subject_for_agent
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.marketplace.credential_requirements import (
    list_bindings,
    parse_requirements,
    skill_credential_candidates,
)
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.agent_workflow import AgentWorkflowLink
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.model import Model
from app.models.room import Room, RoomAgent
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool
from app.services.readiness_service import chat_identity
from app.services.room_work_command_scope import stale


def _credential_ref(credential: Credential) -> dict[str, str | None]:
    return {
        "id": str(credential.id),
        "version": credential.updated_at.isoformat(),
        "owner_user_id": str(credential.user_id) if credential.user_id else None,
    }


async def _model_candidates(
    db: AsyncSession,
    agent: Agent,
    model: Model,
    access: AgentCredentialAccess,
    *,
    primary: bool,
    authz: AuthzService | None,
) -> list[dict[str, str | None]]:
    """Decryption can fail at any tier. Consent covers the ordered set of eligible accounts."""
    if _allows_keyless_dev_model(model):
        return []
    account = access.subject_context
    rows = (
        select(Credential)
        .options(CREDENTIAL_POLICY_COLUMNS)
        .execution_options(populate_existing=True)
    )
    chosen: dict[UUID, Credential] = {}
    explicit_ids = (
        [agent.llm_credential_id, model.default_credential_id]
        if primary
        else [model.default_credential_id]
    )
    for credential_id in explicit_ids:
        if credential_id is None or credential_id in chosen:
            continue
        row = await db.scalar(rows.where(Credential.id == credential_id))
        if row is None:
            continue
        owned = _credential_owned_by_subject(row, account)
        if (
            owned
            or await _company_usable(db, row, agent, access, authz=authz)
            or (
                primary
                and row.id == agent.llm_credential_id
                and await llm_credential_delegated(row, agent, access, authz=authz)
            )
        ):
            chosen[row.id] = row
    definition = PROVIDER_TO_DEFINITION_KEY.get(model.provider)
    if primary and definition:
        matching = rows.where(
            Credential.status == "active", Credential.definition_key == definition
        )
        personal = await db.scalar(
            private_scoped(matching, Credential, account)
            .where(Credential.is_system.is_(False))
            .order_by(Credential.created_at.desc())
            .limit(1)
        )
        if personal is not None:
            chosen[personal.id] = personal
        companies = await db.scalars(
            matching.where(
                Credential.tenant_id == account.tenant_id,
                Credential.scope == "tenant",
                Credential.org_id.is_(None),
            ).order_by(Credential.created_at.desc(), Credential.id)
        )
        for company in companies:
            if await _company_usable(db, company, agent, access, authz=authz):
                chosen[company.id] = company
    return [_credential_ref(row) for row in chosen.values()]


async def _model_terms(
    db: AsyncSession,
    agent: Agent,
    access: AgentCredentialAccess,
    authz: AuthzService | None,
    *,
    unattended: bool = False,
) -> tuple[list[dict[str, object]], bool]:
    try:
        ids = [agent.model_id, *(UUID(raw) for raw in agent.model_fallback_list or ())]
    except (TypeError, ValueError) as exc:
        raise room_not_found() from exc
    models = {
        row.id: row
        for row in await db.scalars(
            select(Model)
            .where(Model.id.in_(ids), Model.kind == "chat", model_scope(access.context.tenant_id))
            .execution_options(populate_existing=True)
        )
    }
    if set(ids) != models.keys():
        raise room_not_found()
    result = []
    for index, model_id in enumerate(ids):
        model = models[model_id]
        route = [model.provider, model.base_url, model.model_name]
        result.append(
            {
                "model_id": str(model_id),
                **({"keyless": _allows_keyless_dev_model(model)} if unattended else {}),
                "route_digest": recovery_digest(
                    access.context.tenant_id, "room-consent-model", route
                ),
                "default_credential_id": str(model.default_credential_id)
                if model.default_credential_id
                else None,
                "credential_candidates": await _model_candidates(
                    db, agent, model, access, primary=index == 0, authz=authz
                ),
                "input_unit_price": str(model.cost_per_input_token)
                if model.cost_per_input_token is not None
                else None,
                "output_unit_price": str(model.cost_per_output_token)
                if model.cost_per_output_token is not None
                else None,
            }
        )
    free = all(
        model.cost_per_input_token == 0 and model.cost_per_output_token == 0
        for model in models.values()
    )
    return result, free


async def _resource_terms(
    db: AsyncSession,
    agent: Agent,
    access: AgentCredentialAccess,
    authz: AuthzService | None,
) -> list[dict[str, object]]:
    org = access.context
    resolver = RunCredentialResolver(db, subject_for_agent(agent, org, access.identity), authz)
    tools = await db.scalars(
        select(Tool)
        .join(AgentToolLink)
        .where(
            AgentToolLink.agent_id == agent.id,
            AgentToolLink.link_status == "active",
        )
        .order_by(Tool.id)
        .execution_options(populate_existing=True)
    )
    servers = await db.scalars(
        select(McpServer)
        .join(McpTool)
        .join(AgentMcpToolLink)
        .where(
            AgentMcpToolLink.agent_id == agent.id,
            AgentMcpToolLink.link_status == "active",
        )
        .order_by(McpServer.id)
        .execution_options(populate_existing=True)
    )
    resources: Sequence[tuple[str, Tool | McpServer]] = [
        *(("tool", tool) for tool in tools),
        *(("mcp_server", server) for server in servers.unique()),
    ]
    result: list[dict[str, object]] = []
    for kind, row in resources:
        if (row.org_id, row.tenant_id) != (org.org_id, org.tenant_id) and not (
            row.is_system and row.org_id is None and row.tenant_id is None
        ):
            raise room_not_found()
        credential = await resolver.credential_for(row, kind, metadata_only=True)
        result.append(
            {
                "kind": kind,
                "resource_id": str(row.id),
                "mode": row.credential_mode,
                "credential": _credential_ref(credential) if credential else None,
            }
        )
    links = await db.scalars(
        select(AgentSkillLink)
        .where(
            AgentSkillLink.agent_id == agent.id,
            AgentSkillLink.link_status == "active",
        )
        .options(
            joinedload(AgentSkillLink.skill).load_only(
                Skill.user_id,
                Skill.org_id,
                Skill.tenant_id,
                Skill.credential_requirements,
            )
        )
        .order_by(AgentSkillLink.skill_id)
        .execution_options(populate_existing=True)
    )
    account = access.subject_context
    for link in links:
        skill = link.skill
        if (skill.org_id, skill.tenant_id) != (org.org_id, org.tenant_id):
            raise room_not_found()
        requirements = parse_requirements(skill)
        bindings = (
            await list_bindings(db, skill=skill, context=account)
            if requirements and skill.user_id == account.user_id
            else []
        )
        candidates = await skill_credential_candidates(
            db,
            context=account,
            requirements=requirements,
            bindings=bindings,
            agent_skill_config=link.config,
            metadata_only=True,
        )
        result.append(
            {
                "kind": "skill",
                "resource_id": str(skill.id),
                "credentials": [
                    {
                        "requirement_digest": recovery_digest(
                            org.tenant_id, "room-consent-skill", req.key
                        ),
                        "credential_id": str(cred.id) if cred is not None else None,
                    }
                    for req, cred in candidates
                ],
            }
        )
    return result


async def _actor_terms(
    db: AsyncSession,
    requester: OrgContext,
    agent: Agent,
    identity: AgentRunIdentity,
    authz: AuthzService | None,
    *,
    unattended: bool = False,
) -> dict[str, object]:
    if (agent.tenant_id, agent.org_id) != (
        requester.tenant_id,
        requester.org_id,
    ) or agent.archived_at is not None:
        raise room_not_found()
    access = AgentCredentialAccess(requester, identity)
    models, catalog_zero = await _model_terms(db, agent, access, authz, unattended=unattended)
    connections = await _resource_terms(db, agent, access, authz)
    workflow_ids = await db.scalars(
        select(AgentWorkflowLink.workflow_id)
        .where(AgentWorkflowLink.agent_id == agent.id, AgentWorkflowLink.link_status == "active")
        .order_by(AgentWorkflowLink.workflow_id)
    )
    # An add-on can reach a provider that the chat model's two token rates do not price.
    extensions = {
        "workflows": [str(workflow_id) for workflow_id in workflow_ids],
        "middleware": agent.middleware_configs or [],
        "async_subagents": (agent.runtime_policy or {}).get("async_subagents"),
        "model_options": agent.model_params or {},
    }
    return {
        "agent_id": str(agent.id),
        "identity_mode": identity.identity_mode,
        "credential_subject_user_id": str(identity.credential_subject_user_id),
        "models": models,
        "connections": connections,
        "provider_config_digest": recovery_digest(
            requester.tenant_id, "room-consent-extensions", extensions
        ),
        "catalog_zero_only": catalog_zero and not connections and not any(extensions.values()),
    }


async def consent_terms(
    db: AsyncSession,
    requester: OrgContext,
    request: RoomRequest,
    agent: Agent,
    *,
    authz: AuthzService | None = None,
) -> dict[str, object]:
    """Internal receipt material. The command service authorizes the room and original requester."""
    if (requester.user_id, requester.org_id, requester.tenant_id) != (
        request.requester_user_id,
        request.org_id,
        request.tenant_id,
    ):
        raise room_not_found()
    return await room_connection_terms(
        db,
        requester,
        request.room_id,
        agent,
        request.max_cost_usd,
        authz=authz,
    )


async def room_connection_terms(
    db: AsyncSession,
    requester: OrgContext,
    room_id: UUID,
    agent: Agent,
    max_cost_usd: Decimal | None,
    *,
    authz: AuthzService | None,
    unattended: bool = False,
) -> dict[str, object]:
    membership = await db.execute(
        select(RoomAgent.id, Room.work_generation)
        .join(Room, Room.id == RoomAgent.room_id)
        .where(
            RoomAgent.room_id == room_id,
            RoomAgent.agent_id == agent.id,
            RoomAgent.org_id == requester.org_id,
            RoomAgent.tenant_id == requester.tenant_id,
            RoomAgent.agent_owner_id_snapshot == agent.user_id,
        )
    )
    invitation = membership.one_or_none()
    if invitation is None:
        raise room_not_found()
    query = select(Agent).options(raiseload("*")).execution_options(populate_existing=True)
    root = await db.scalar(query.where(Agent.id == agent.id))
    if root is None:
        raise room_not_found()
    if unattended:
        identity = resolve_agent_run_identity(
            agent_id=root.id,
            agent_owner_user_id=root.user_id,
            runtime_name=root.runtime_name,
            identity_mode=root.identity_mode,
            source=AgentRunSource.TRIGGER,
            caller_user_id=None,
        )
    else:
        identity = chat_identity(root, requester)
    actors = [await _actor_terms(db, requester, root, identity, authz, unattended=unattended)]
    # Custom subagents are built one hop deep; per-user children keep the original caller.
    children = await db.scalars(
        query.join(AgentSubAgentLink, AgentSubAgentLink.sub_agent_id == Agent.id)
        .where(
            AgentSubAgentLink.parent_agent_id == root.id,
            AgentSubAgentLink.link_status == "active",
        )
        .order_by(Agent.id)
    )
    for child in children:
        if unattended and (child.identity_mode != "fixed" or child.user_id != requester.user_id):
            raise room_not_found()
        actors.append(
            await _actor_terms(
                db,
                requester,
                child,
                derive_child_agent_run_identity(identity, child),
                authz,
                unattended=unattended,
            )
        )
    zero_quote = all(actor["catalog_zero_only"] is True for actor in actors)
    return {
        "target_agent_id": str(root.id),
        "room_agent_id": str(invitation[0]),
        "room_generation": invitation[1],
        "actors": actors,
        "billed_user_id": str(requester.user_id),
        "estimated_cost_usd": 0 if zero_quote else None,
        "cost_estimate_basis": "zero_catalog_rates" if zero_quote else "unquoted",
        "request_max_cost_usd": format(max_cost_usd.normalize(), "f")
        if max_cost_usd is not None
        else None,
    }


async def recheck_room_command_consent(
    db: AsyncSession,
    context: OrgContext,
    command: RoomWorkCommand,
    *,
    authz: AuthzService | None = None,
) -> None:
    """Before inbox admission, match the requester-approved receipt to this exact live attempt."""
    rows = await db.execute(
        select(RoomRequest, RoomAssignment, RoomWorkCommand)
        .select_from(RoomWorkCommand)
        .join(RoomAssignment, RoomAssignment.id == RoomWorkCommand.result_assignment_id)
        .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .where(
            RoomWorkCommand.id == command.id,
            RoomWorkCommand.tenant_id == context.tenant_id,
            RoomWorkCommand.org_id == context.org_id,
            RoomWorkCommand.actor_user_id == context.user_id,
            RoomWorkCommand.operation.in_(
                ("retry", "followup", "reassign", "confirm_retry", "confirm_proposal")
            ),
            RoomWorkCommand.status == "applied",
            RoomRequest.requester_user_id == context.user_id,
            RoomAssignment.room_id == RoomWorkCommand.room_id,
            RoomAssignment.task_id == RoomWorkCommand.task_id,
            RoomAssignment.request_id == RoomWorkCommand.request_id,
            RoomAssignment.agent_id == RoomWorkCommand.target_agent_id,
            RoomAssignment.is_current.is_(True),
        )
        .execution_options(populate_existing=True)
    )
    record = rows.one_or_none()
    if record is None:
        raise room_not_found()
    request, assignment, receipt = record
    if isinstance(context, RoomExecutionContext) and (
        context.room_id,
        context.request_id,
        context.task_id,
        context.assignment_id,
        context.agent_id,
        context.room_agent_id,
    ) != (
        assignment.room_id,
        assignment.request_id,
        assignment.task_id,
        assignment.id,
        assignment.agent_id,
        assignment.room_agent_id,
    ):
        raise room_not_found()
    _, period, target = await require_room_work_actor(
        db,
        context,
        assignment.room_id,
        assignment.agent_id,
        authz=authz,
    )
    if period.id != request.member_period_id:
        raise room_not_found()
    current = await consent_terms(db, context, request, target, authz=authz)
    if receipt.snapshot.get("plan_step") is not None:
        from app.services.room_collaboration import checked_step, require_plan_policy

        step = checked_step(request, receipt)
        run = (request.routing_verdict or {}).get("plan_run") or {}
        await require_plan_policy(db, context, target, automatic=run["automatic"])
        if request.plan_state != "running" or run.get("pins", {}).get(
            str(step.agent_id)
        ) != recovery_digest(request.tenant_id, "room-plan-consent", current):
            raise stale()
    if (
        current["room_agent_id"] != str(assignment.room_agent_id)
        or receipt.snapshot.get("terms") != current
    ):
        raise stale()
