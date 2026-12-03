"""The original requester, live delegation and physical participant must still agree."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import (
    AgentRunIdentity,
    AgentRunSource,
    derive_child_agent_run_identity,
    resolve_agent_run_identity,
)
from app.agent_runtime.room_actor_access import room_actor_access
from app.authz.client import CheckQuery
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.organization import OrganizationMember
from app.tenancy.attribution import attribute_child, attribute_run
from tests.authz.authz_service_testkit import RecordingClient
from tests.authz.d04_support import OTHER_USER_ID, allow, grant_to_me
from tests.authz.e01_support import add_agent
from tests.authz.revocation_testkit import revoke
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@dataclass
class Actors:
    context: RoomExecutionContext
    root: AgentRunIdentity
    child: AgentRunIdentity
    client: RecordingClient
    grant: tuple[str, str, str]


async def _actors(
    db: AsyncSession,
    root_mode: str = "fixed",
    *,
    child_mode: str = "per_user",
    child_owner_id: UUID | None = None,
) -> Actors:
    rows = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID, identity_mode=root_mode)
    await grant_to_me(db, "agent", rows.agent.id)
    if child_owner_id is None:
        child_owner_id = uuid4()
        await ensure_unit_scope(
            db,
            CurrentUser(
                id=child_owner_id,
                name="Child owner",
                email="child-owner@test.com",
                is_super_user=False,
            ),
        )
    child = await add_agent(db, owner=child_owner_id)
    child.identity_mode = child_mode
    attribution = attribute_run("chat", rows.actor, rows.agent)
    rows.run.on_behalf_of_user_id = attribution.on_behalf_of_user_id
    db.add(AgentSubAgentLink(parent_agent_id=rows.agent.id, sub_agent_id=child.id))
    for actor, role, path, accounts in (
        (rows.agent, "root", [], attribution),
        (
            child,
            "subagent",
            [str(rows.agent.id), str(child.id)],
            attribute_child(attribution, child),
        ),
    ):
        db.add(
            ConversationRunAgent(
                run_id=rows.run.id,
                agent_id=actor.id,
                agent_id_snapshot=actor.id,
                role=role,
                path=path,
                identity_mode_at_accept=actor.identity_mode,
                **accounts.participant_columns(),
            )
        )
    await db.flush()
    principal = f"agent:{rows.agent.id}" if root_mode == "fixed" else f"user:{rows.actor.user_id}"
    grant = (principal, "can_run", f"agent:{child.id}")
    rights = allow(
        ("can_view", f"room:{rows.room.id}"),
        ("can_request", f"room:{rows.room.id}"),
        ("can_run", f"agent:{rows.agent.id}"),
    )
    client = RecordingClient(allowed=rights | {grant})
    await bind_request_authz(
        AuthzService(client, mode="enforce", enforce_types=frozenset({"room", "agent"}))
    )
    root = resolve_agent_run_identity(
        agent_id=rows.agent.id,
        agent_owner_user_id=rows.agent.user_id,
        identity_mode=root_mode,
        runtime_name=rows.agent.runtime_name,
        source=AgentRunSource.CHAT,
        caller_user_id=rows.actor.user_id,
    )
    identity = derive_child_agent_run_identity(root, child)
    return Actors(await room_context_for_run(db, rows.run.id), root, identity, client, grant)


@pytest.mark.parametrize("root_mode", ["fixed", "per_user"])
async def test_each_child_dispatch_requires_the_roots_current_chat_grant(
    db: AsyncSession, root_mode: str
) -> None:
    case = await _actors(db, root_mode)
    root_plan = await room_actor_access(db, case.context, case.root)
    assert root_plan.subject.account_user_id == case.root.credential_subject_user_id
    case.client.queries.clear()
    plan = await room_actor_access(db, case.context, case.child)
    assert plan.agent.id == case.child.agent_id
    assert plan.subject.account_user_id == case.context.user_id
    assert plan.subject.principal.run_source == "SUBAGENT"
    assert any(
        isinstance(query, CheckQuery)
        and (query.user, query.relation, query.object) == case.grant
        and query.context["run_source"] == "CHAT"
        for query in case.client.queries
    )
    case.client.allowed -= {case.grant}
    with pytest.raises(AppError):
        await room_actor_access(db, case.context, case.child)


@pytest.mark.parametrize("child_mode", ["fixed", "per_user"])
async def test_parent_account_owns_child_but_caller_still_needs_root_permission(
    db: AsyncSession, child_mode: str
) -> None:
    case = await _actors(db, child_mode=child_mode, child_owner_id=OTHER_USER_ID)
    case.client.allowed -= {case.grant}
    case.client.queries.clear()
    plan = await room_actor_access(db, case.context, case.child)
    expected_account = OTHER_USER_ID if child_mode == "fixed" else case.context.user_id
    assert plan.subject.account_user_id == expected_account
    assert [
        (query.user, query.object)
        for query in case.client.queries
        if isinstance(query, CheckQuery) and query.relation == "can_run"
    ] == [(f"user:{case.context.user_id}", f"agent:{case.root.agent_id}")]
    case.client.allowed -= {
        (f"user:{case.context.user_id}", "can_run", f"agent:{case.root.agent_id}")
    }
    with pytest.raises(AppError):
        await room_actor_access(db, case.context, case.child)


async def test_pending_revocation_of_parent_delegation_blocks_its_own_child(
    db: AsyncSession,
) -> None:
    case = await _actors(db, child_owner_id=OTHER_USER_ID)
    case.client.allowed -= {case.grant}
    assert (await room_actor_access(db, case.context, case.child)).agent.id == case.child.agent_id
    await revoke(
        db,
        case.context.org_id,
        case.context.tenant_id,
        "grant",
        f"agent:{case.child.agent_id}",
        f"agent:{case.root.agent_id}",
    )
    with pytest.raises(AppError):
        await room_actor_access(db, case.context, case.child)


@pytest.mark.parametrize("mutation", ["unlink", "archive", "member", "new_child", "caller", "mode"])
async def test_one_hop_child_requires_its_live_account_link_and_original_admission(
    db: AsyncSession, mutation: str
) -> None:
    case = await _actors(db)
    child = case.child
    assert (await room_actor_access(db, case.context, child)).agent.id == child.agent_id
    if mutation == "unlink":
        await db.execute(
            update(AgentSubAgentLink)
            .where(AgentSubAgentLink.sub_agent_id == child.agent_id)
            .values(link_status="broken", broken_reason="delegator_lost_access")
        )
    elif mutation == "archive":
        await db.execute(
            update(Agent).where(Agent.id == child.agent_id).values(archived_at=datetime.now(UTC))
        )
    elif mutation == "member":
        await db.execute(
            update(OrganizationMember)
            .where(
                OrganizationMember.org_id == case.context.org_id,
                OrganizationMember.user_id == child.agent_owner_user_id,
            )
            .values(status="removed")
        )
    elif mutation == "new_child":
        replacement = await add_agent(db, owner=child.agent_owner_user_id)
        db.add(AgentSubAgentLink(parent_agent_id=case.root.agent_id, sub_agent_id=replacement.id))
        case.client.allowed |= {(case.grant[0], "can_run", f"agent:{replacement.id}")}
        child = derive_child_agent_run_identity(case.root, replacement)
    elif mutation == "caller":
        child = replace(
            child, caller_user_id=OTHER_USER_ID, credential_subject_user_id=OTHER_USER_ID
        )
    else:
        await db.execute(
            update(Agent).where(Agent.id == child.agent_id).values(identity_mode="fixed")
        )
    await db.flush()
    with pytest.raises(AppError):
        await room_actor_access(db, case.context, child)


@pytest.mark.parametrize("role", ["root", "subagent"])
@pytest.mark.parametrize(
    ("column", "invalid"),
    [
        ("identity_mode_at_accept", None),
        ("resource_owner_user_id", None),
        ("credential_subject_user_id", None),
        ("on_behalf_of_user_id", None),
        ("invoker_type", "schedule"),
        ("path", ["unexpected"]),
    ],
)
async def test_child_refuses_drift_in_either_physical_participant(
    db: AsyncSession, role: str, column: str, invalid: UUID | str | list[str] | None
) -> None:
    case = await _actors(db)
    await db.execute(
        update(ConversationRunAgent)
        .where(
            ConversationRunAgent.run_id == case.context.run_id, ConversationRunAgent.role == role
        )
        .values({column: invalid})
    )
    with pytest.raises(AppError):
        await room_actor_access(db, case.context, case.child)
