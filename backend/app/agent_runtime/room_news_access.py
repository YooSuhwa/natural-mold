"""Authorize the registered news tool's personal connection without opening it early."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.room_actor_policy import RoomToolConnection
from app.agent_runtime.room_news_binding import (
    RoomNewsSelection,
    news_approval_configured,
    run_news_selection,
)
from app.agent_runtime.runtime_policy import (
    resolve_runtime_policy,
    validate_runtime_policy_snapshot,
)
from app.approvals.tool_modes import decide
from app.authz.connection_pins import pinned_profiles, profile_for, run_profiles
from app.authz.conversation_agent_checks import current_authz
from app.authz.credential_binding_scope import binding_of, my_bindings, selected_binding
from app.authz.execution_transaction_tracker import TransactionState, current_state
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.organization_execution_proof import execution_scope, live_proof
from app.authz.principal import Principal
from app.authz.revocations import DecisionStamp, decision_stamp, stamp_is_current
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import require_room_revocations_clear
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import (
    recheck_room_execution,
    room_context_for_approval,
    room_context_for_question,
    room_execution_preflight_current,
)
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_question_fields import room_question_runtime_enabled
from app.conversation_gate.room_text import read_room_text_policy
from app.conversation_runs.room_controls import supports_room_controls
from app.credentials.run_resolution import RunCredentialResolver
from app.credentials.run_subject import subject_for_caller
from app.guardrails.policy import tool_risk_from_settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.organization import Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.tool import AgentToolLink, Tool
from app.outbound.hosts import host_allowed
from app.tools.definitions.naver_search import news_definition
from app.tools.keys import ToolRef, resolved_default
from app.tools.risk import ToolRiskLevel

NEWS_HOST = "openapi.naver.com"
_POLICY_IDENTITY = "room_news_policy"


def _personal_context(context: RoomExecutionContext) -> bool:
    return (
        isinstance(context, RoomExecutionContext)
        and supports_room_controls(context.control_version)
        and context.identity_mode == "per_user"
        and context.credential_subject_user_id == context.user_id
        and context.run_id is not None
    )


async def _current_context(db: AsyncSession, context: RoomExecutionContext) -> None:
    if not _personal_context(context):
        raise room_not_found()
    if room_execution_preflight_current(db, context):
        return
    if context.access == "execute":
        await recheck_room_execution(db, context)
        return
    if context.question_id:
        fresh = await room_context_for_question(
            db, context.question_id, actor=context, stage=context.access
        )
    elif context.approval_id:
        fresh = await room_context_for_approval(
            db, context.approval_id, actor=context, stage=context.access
        )
    else:
        raise room_not_found()
    if fresh != context:
        raise room_not_found()


_PROFILE_IDENTITY = object()


async def _room_profiles(
    db: AsyncSession, context: RoomExecutionContext
) -> Mapping[str, Any] | None:
    if context.run_id is None:
        return None
    run = await db.scalar(
        select(ConversationRun)
        .execution_options(populate_existing=True, identity_token=_PROFILE_IDENTITY)
        .options(
            load_only(
                ConversationRun.metadata_json,
                ConversationRun.source,
                ConversationRun.parent_run_id,
                ConversationRun.conversation_id,
                ConversationRun.tenant_id,
                ConversationRun.org_id,
                ConversationRun.user_id,
                raiseload=True,
            )
        )
        .where(
            ConversationRun.id == context.run_id,
            ConversationRun.conversation_id == context.conversation_id,
            ConversationRun.agent_id == context.agent_id,
            private_scope_predicate(ConversationRun, context),
        )
    )
    if run is None:
        raise room_not_found()
    return await run_profiles(db, run)


async def _candidate(
    db: AsyncSession,
    context: RoomExecutionContext,
    *,
    tool_id: UUID,
    credential_id: UUID | None = None,
    active: bool = False,
    locking: bool = False,
) -> tuple[Tool, UUID, UUID | None] | None:
    """Only the exact linked tool and its requester's binding, even if it needs repair."""
    with pinned_profiles(await _room_profiles(db, context)):
        profile_id = profile_for("tool", tool_id)
    statement = (
        select(
            Tool,
            Binding.profile_id,
            Credential.id,
            Credential.allowed_hosts,
            Agent.runtime_policy,
            Agent.middleware_configs,
        )
        .select_from(Agent)
        .join(AgentToolLink, AgentToolLink.agent_id == Agent.id)
        .join(Tool, Tool.id == AgentToolLink.tool_id)
        .join(Binding, binding_of("tool", tool_id) & my_bindings(context))
        .where(selected_binding(profile_id))
        .join(Credential, Credential.id == Binding.credential_id)
        .options(
            load_only(
                Tool.id,
                Tool.name,
                Tool.parameters,
                Tool.approval_default,
                Tool.user_id,
                Tool.is_system,
                Tool.org_id,
                Tool.tenant_id,
                Tool.credential_mode,
                Tool.credential_definition_key,
                Tool.credential_id,
                raiseload=True,
            )
        )
        .where(
            Agent.id == context.agent_id,
            private_scope_predicate(
                Agent, OrgContext(context.org_id, context.tenant_id, context.agent_owner_user_id)
            ),
            Agent.identity_mode == "per_user",
            Agent.archived_at.is_(None),
            Agent.runtime_profile == "standard",
            AgentToolLink.link_status == "active",
            Tool.id == tool_id,
            Tool.org_id == context.org_id,
            Tool.tenant_id == context.tenant_id,
            Tool.user_id.is_not(None),
            Tool.is_system.is_(False),
            Tool.enabled.is_(True),
            Tool.registration_state == "approved",
            Tool.definition_key == news_definition.key,
            Tool.name.in_((news_definition.key, news_definition.display_name)),
            Tool.credential_definition_key == "naver_search",
            Tool.credential_mode == "per_user",
            Tool.credential_id.is_(None),
            private_scope_predicate(Credential, context),
            Credential.scope == "personal",
            Credential.is_system.is_(False),
            Credential.definition_key == "naver_search",
            Credential.status.in_(("active",) if active else ("active", "expired")),
        )
        .execution_options(populate_existing=True, identity_token=_POLICY_IDENTITY)
    )
    if credential_id is not None:
        statement = statement.where(Credential.id == credential_id)
    if locking:
        statement = statement.with_for_update(read=True, of=(Tool, Binding, Credential))
    row = (await db.execute(statement)).tuples().one_or_none()
    if row is None:
        return None
    tool, profile, credential, hosts, current_policy, middleware = row

    if (
        tool.parameters not in (None, {})
        or not isinstance(hosts, list)
        or not all(isinstance(host, str) for host in hosts)
        or not host_allowed(NEWS_HOST, hosts)
        or not news_approval_configured(middleware)
    ):
        return None
    pin = (
        (
            await db.execute(
                select(
                    Conversation.runtime_policy_snapshot,
                    Conversation.runtime_policy_version,
                    Conversation.runtime_policy_hash,
                    Conversation.runtime_policy_source,
                ).where(
                    Conversation.id == context.conversation_id,
                    Conversation.agent_id == context.agent_id,
                    private_scope_predicate(Conversation, context),
                )
            )
        )
        .tuples()
        .one_or_none()
    )
    if pin is None or (pin[1], pin[2]) != (context.policy_version, context.policy_hash):
        return None
    pinned = validate_runtime_policy_snapshot(*pin)
    if pinned is None or not room_question_runtime_enabled(
        await read_room_publication_policy(db, context.tenant_id)
    ):
        return None
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == context.tenant_id))
    company = await tool_risk_from_settings(db, context.tenant_id, settings)
    ref = ToolRef(
        f"tool:{tool.id}", news_definition.key, default=resolved_default(tool.approval_default)
    )
    for policy in (pinned, resolve_runtime_policy(current_policy)):
        decision = decide(
            ref,
            ToolRiskLevel.READ_ONLY,
            "chat",
            settings=policy.effective.tool_approval,
            company=company,
            legacy_always=frozenset({news_definition.key}),
        )
        if decision.kind != "ask":
            return None
    return tool, credential, profile


def _plan_tools(plan: RuntimeAccessPlan, context: RoomExecutionContext) -> list[UUID]:
    if (
        not _personal_context(context)
        or plan.agent.id != context.agent_id
        or plan.subject.context != context
        or plan.subject.principal != Principal.for_user(context)
        or plan.subject.account_user_id != context.user_id
        or plan.subject.read_only
    ):
        return []
    return [
        link.tool_id
        for link in plan.tool_links
        if link.link_status == "active"
        and link.tool is not None
        and link.tool.definition_key == news_definition.key
    ]


@dataclass(slots=True)
class _DecidedTools:
    state: TransactionState
    savepoint: int
    authorized: dict[tuple[RoomExecutionContext, RoomNewsSelection], DecisionStamp] = field(
        default_factory=dict
    )


async def _require_resource(
    db: AsyncSession,
    context: RoomExecutionContext,
    tool: Tool,
    selection: RoomNewsSelection,
    plan: RuntimeAccessPlan | None,
) -> None:
    obj = f"tool:{tool.id}"
    await require_room_revocations_clear(
        db, context, (obj, f"credential:{selection.credential_id}")
    )
    if tool.user_id == context.user_id:
        return
    state = current_state(db)
    if state is None:
        raise room_not_found()
    memo = db.info.get(_POLICY_IDENTITY)
    if (
        not isinstance(memo, _DecidedTools)
        or memo.state is not state
        or memo.savepoint != state.savepoint_generation
    ):
        memo = _DecidedTools(state, state.savepoint_generation)
        db.info[_POLICY_IDENTITY] = memo
    key = (context, selection)
    proven = plan.decided if plan is not None else frozenset()
    if previous := memo.authorized.get(key):
        if not await stamp_is_current(db, previous):
            raise room_not_found()
        return
    locked = state.proof is not None or state.room_command is not None or state.lock_count > 0
    if locked and obj not in proven:
        raise room_not_found()
    resolver = RunCredentialResolver(
        db, plan.subject if plan else subject_for_caller(context), current_authz(), decided=proven
    )
    stamp = await decision_stamp(db, context.org_id)
    await resolver.require_resource(tool, "tool", room_not_found())
    if not await stamp_is_current(db, stamp):
        raise room_not_found()
    memo.authorized[key] = stamp


async def select_room_news(
    db: AsyncSession, plan: RuntimeAccessPlan, context: RoomExecutionContext
) -> tuple[RoomNewsSelection, UUID | None] | None:
    """Select from the actor's authorized links, retaining no value or credential label."""
    tools = _plan_tools(plan, context)
    if len(tools) != 1:
        return None
    found = await _candidate(db, context, tool_id=tools[0])
    if found is None:
        return None
    tool, credential_id, profile = found
    selection = RoomNewsSelection(tool.id, credential_id)
    await _require_resource(db, context, tool, selection, plan)
    return selection, profile


async def require_room_news_selection(
    db: AsyncSession,
    context: RoomExecutionContext,
    selection: RoomNewsSelection,
    *,
    active: bool = False,
    plan: RuntimeAccessPlan | None = None,
) -> None:
    """Reauthorize metadata for the source, without opening the credential."""
    await _current_context(db, context)
    if plan is not None and _plan_tools(plan, context) != [selection.tool_id]:
        raise room_not_found()
    found = await _candidate(
        db, context, tool_id=selection.tool_id, credential_id=selection.credential_id, active=active
    )
    if found is None:
        raise room_not_found()
    await _require_resource(db, context, found[0], selection, plan)


async def _locked_resource(
    db: AsyncSession,
    context: RoomExecutionContext,
    selection: RoomNewsSelection,
    *,
    policy_digest: str,
    active: bool,
) -> Tool:
    proof = live_proof(db)
    if (
        not _personal_context(context)
        or proof is None
        or not room_execution_preflight_current(db, context)
    ):
        raise room_not_found()
    proof.require_scope(execution_scope(context))

    run = await db.scalar(
        select(ConversationRun)
        .options(load_only(ConversationRun.metadata_json, raiseload=True))
        .where(
            ConversationRun.id == context.run_id,
            ConversationRun.conversation_id == context.conversation_id,
            private_scope_predicate(ConversationRun, context),
            ConversationRun.agent_id == context.agent_id,
            ConversationRun.status == "running",
            ConversationRun.is_active.is_(True),
        )
        .execution_options(populate_existing=True, identity_token=_POLICY_IDENTITY)
    )
    if run is None or run_news_selection(run) != selection:
        raise room_not_found()
    current = await read_room_text_policy(db, context.tenant_id)
    if room_policy_semantic_digest(current) != policy_digest:
        raise room_not_found()
    found = await _candidate(
        db,
        context,
        tool_id=selection.tool_id,
        credential_id=selection.credential_id,
        active=active,
        locking=True,
    )
    if found is None:
        raise room_not_found()
    tool, _, _ = found
    await _require_resource(db, context, tool, selection, None)
    return tool


async def require_locked_room_news_selection(
    db: AsyncSession,
    context: RoomExecutionContext,
    selection: RoomNewsSelection,
    *,
    policy_digest: str,
) -> None:
    """Check the captured binding under Room locks using the resource's earlier grant."""
    await _locked_resource(db, context, selection, policy_digest=policy_digest, active=False)


async def room_news_headers(
    db: AsyncSession,
    context: RoomExecutionContext,
    selection: RoomNewsSelection,
    *,
    query: str,
    call_id: str,
    policy_digest: str,
) -> dict[str, str]:
    """Consume the requester's approval before opening even their own credential."""
    if not _personal_context(context) or context.access != "execute":
        raise room_not_found()
    await recheck_room_execution(db, context, before_tool=True)
    await require_room_news_selection(db, context, selection, active=True)
    await acquire_execution_proof(db, context)
    tool = await _locked_resource(db, context, selection, policy_digest=policy_digest, active=True)
    from app.approvals.room_news_dispatch import require_room_news_dispatch_approval

    await require_room_news_dispatch_approval(db, context, query, call_id)
    resolver = RunCredentialResolver(
        db, subject_for_caller(context), current_authz(), decided=frozenset({f"tool:{tool.id}"})
    )
    with pinned_profiles(await _room_profiles(db, context)):
        resolved = await resolver.tool(tool)
    if (
        resolved is None
        or resolved.mode != "per_user"
        or resolved.credential_id != selection.credential_id
        or resolved.credential_subject_id != context.user_id
        or not host_allowed(NEWS_HOST, resolved.allowed_hosts)
    ):
        raise room_not_found()
    values = resolved.values.reveal() or {}
    client, secret = values.get("client_id"), values.get("client_secret")
    if not isinstance(client, str) or not client or not isinstance(secret, str) or not secret:
        raise room_not_found()
    return {"client_id": client, "client_secret": secret}


async def recheck_locked_news(
    db: AsyncSession, context: RoomExecutionContext, tools: tuple[RoomToolConnection, ...]
) -> None:
    """Recheck the physical run's selected connection under the Room execution locks."""
    for tool in tools:
        if tool.news_policy_digest is None:
            continue
        if tool.credential_id is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        await require_locked_room_news_selection(
            db,
            context,
            RoomNewsSelection(tool.resource_id, tool.credential_id),
            policy_digest=tool.news_policy_digest,
        )
