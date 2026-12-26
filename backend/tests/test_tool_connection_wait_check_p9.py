"""Check requests and the leader check job of tool connection waits (2-5).

The waits are inserted directly (they are created in P11). The agent of each
conversation has a required per-user tool; the credential resolver, the requirement
check and the queue claim are real. Only the wake-up of the released queue is a spy.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_runtime
from app import scheduler_tool_connection_waits as job
from app.agent_runtime.identity import AgentRunSource
from app.authz import denials, runtime
from app.authz.client import AuthzUnavailable
from app.authz.conversation_scope import require_conversation_agent_id
from app.authz.org_context import OrgContext
from app.conversation_gate.policy import GatePolicy
from app.credentials import connection_requirements as requirements
from app.credentials import tenant_encryption
from app.dependencies import CurrentUser, get_current_user, get_org_context
from app.marketplace import credential_requirements
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.conversation_run import utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.model import Model
from app.models.organization import OrganizationMember, TenantMember
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.models.user import User
from app.scheduler_job_ids import LeaderSchedulerJobId
from app.services import conversation_run_queue_service, conversation_run_service
from app.services import tool_connection_wait_worker as worker
from app.services.tenants.versioning import etag
from app.services.tool_connection_wait_store import set_requirements
from app.services.tool_connection_waits import request_checks, request_checks_after_change
from tests.authz.g01_support import enforce as g01_enforce
from tests.authz.g01_support import runnable
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

pytestmark = pytest.mark.asyncio

OWNER = unit_context(TEST_USER_ID)


@pytest.fixture(autouse=True)
def leader(monkeypatch: pytest.MonkeyPatch) -> None:
    async def healthy() -> bool:
        return True

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", healthy)
    monkeypatch.setattr(job, "_last_tenant", None)


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    calls: list[UUID] = []

    async def spy(conversation_id: UUID) -> None:
        calls.append(conversation_id)

    monkeypatch.setattr(worker, "dispatch_next_for_conversation", spy)
    return calls


async def _tool(
    db: AsyncSession, conversation_id: UUID, name: str = "crm_lookup", *, required: bool = True
) -> Tool:
    """A per-user tool of the conversation's agent."""
    conversation = await db.get_one(Conversation, conversation_id)
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name=name,
        parameters={},
        credential_mode="per_user",
        credential_definition_key="http_bearer",
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=conversation.agent_id, tool_id=tool.id, required=required))
    await db.commit()
    return tool


def _missing(tool: Tool) -> dict[str, Any]:
    return requirements.requirement(
        reason="missing",
        resource_type="tool",
        resource_id=tool.id,
        resource_name=tool.name,
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="binding",
        tool_names=[tool.name],
    )


async def _credential(
    db: AsyncSession,
    *,
    user_id: UUID = TEST_USER_ID,
    status: str = "active",
    values: dict[str, Any] | None = None,
) -> Credential:
    credential = Credential(
        user_id=user_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        scope="personal",
        definition_key="http_bearer",
        name="CRM key",
        data_encrypted="x",
        key_id="k1",
        status=status,
    )
    db.add(credential)
    await db.flush()
    await tenant_encryption.seal(credential, values or {"token": "crm-secret"}, db=db)
    await db.commit()
    return credential


async def _bind(db: AsyncSession, tool: Tool, credential: Credential) -> None:
    db.add(
        ResourceCredentialBinding(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=credential.user_id,
            resource_type="tool",
            resource_id=tool.id,
            credential_id=credential.id,
        )
    )
    await db.commit()


async def _input(db: AsyncSession, conversation_id: UUID) -> ConversationRunInput:
    queued = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=f"request-{uuid4()}",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "find the customer"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    return queued


async def _wait(
    db: AsyncSession,
    conversation_id: UUID,
    items: list[dict[str, Any]],
    *,
    kind: str = "input",
    input_id: UUID | None = None,
    source_run_id: UUID | None = None,
    wait_id: UUID | None = None,
    **values: Any,
) -> ToolConnectionWait:
    conversation = await db.get_one(Conversation, conversation_id)
    if input_id is None:
        input_id = (await _input(db, conversation_id)).id
    wait = ToolConnectionWait(
        id=wait_id or uuid4(),
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        target_kind=kind,
        input_id=input_id,
        source_run_id=source_run_id,
        **{"status": "waiting", **values},
    )
    db.add(wait)
    await set_requirements(db, wait, items)
    await db.commit()
    return wait


async def _setup(db: AsyncSession, **values: Any) -> tuple[UUID, Tool, ToolConnectionWait]:
    """A conversation whose question waits for its required tool's connection."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    wait = await _wait(db, conversation_id, [_missing(tool)], **values)
    return conversation_id, tool, wait


async def _tick() -> None:
    await job.check_due_tool_connection_waits()


async def _reload(db: AsyncSession, wait: ToolConnectionWait) -> ToolConnectionWait:
    return await db.get_one(ToolConnectionWait, wait.id, populate_existing=True)


async def _make_due(db: AsyncSession, wait: ToolConnectionWait) -> None:
    row = await _reload(db, wait)
    row.available_at = utc_now_naive() - timedelta(seconds=1)
    await db.commit()


async def test_a_binding_save_releases_the_wait_and_wakes_its_queue(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    conversation_id, tool, wait = await _setup(db)
    credential = await _credential(db)

    response = await client.put(
        f"/api/credential-bindings/tool/{tool.id}", json={"credential_id": str(credential.id)}
    )

    assert response.status_code == 200
    asked = await _reload(db, wait)
    assert (asked.status, asked.check_seq) == ("verifying", 1)
    await _tick()
    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "dispatched")
    assert done.continuation_input_id == done.input_id
    assert (done.lease_token, done.lease_until) == (None, None)
    assert woken == [conversation_id]


async def test_the_queue_claim_records_the_run_it_continued(db: AsyncSession) -> None:
    """data, ``continuation_run_id``: filled in the claim transaction of the input."""
    conversation_id, _, wait = await _setup(db, status="released", continuation="dispatched")

    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    await db.commit()

    assert claimed is not None and claimed.input.id == wait.input_id
    assert (await _reload(db, wait)).continuation_run_id == claimed.run.id


async def test_another_users_or_orgs_connection_leaves_my_wait_alone(db: AsyncSession) -> None:
    """2-A6."""
    _, _, wait = await _setup(db)
    other_user = uuid4()
    other_org = uuid4()
    someone_elses = await _credential(db)

    for user_id, org_id in ((other_user, TEST_ORG_ID), (TEST_USER_ID, other_org)):
        await request_checks_after_change(
            db,
            tenant_id=TEST_TENANT_ID,
            credential_id=someone_elses.id,
            user_id=user_id,
            org_id=org_id,
        )

    mine = await _reload(db, wait)
    assert (mine.status, mine.check_seq) == ("waiting", 0)


async def test_a_change_of_a_credential_the_wait_names_asks_for_a_check(
    db: AsyncSession,
) -> None:
    """D6: the credential id link, without any user condition."""
    credential = await _credential(db)
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    item = {
        **_missing(tool),
        "connect": {**_missing(tool)["connect"], "credential_id": str(credential.id)},
    }
    wait = await _wait(db, conversation_id, [item])

    await request_checks_after_change(db, tenant_id=TEST_TENANT_ID, credential_id=credential.id)

    assert (await _reload(db, wait)).status == "verifying"


async def test_a_saved_key_without_a_binding_returns_the_wait_to_waiting(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A7: the key was stored, but the tool has no binding yet."""
    _, tool, wait = await _setup(db, status="verifying")
    await _credential(db)

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome, done.transient_streak) == ("waiting", "unresolved", 0)
    assert [item["resource"]["id"] for item in done.requirements] == [str(tool.id)]
    assert done.last_checked_at is not None and done.lease_token is None
    assert woken == []


async def test_a_bound_credential_still_auth_needed_is_not_connected(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A7: ``auth_needed`` passes a run start's resolver but is not a connection."""
    _, tool, wait = await _setup(db, status="verifying")
    await _bind(db, tool, await _credential(db, status="auth_needed"))

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "unresolved")
    assert woken == []


async def test_a_late_finish_after_its_lease_was_taken_over_changes_nothing(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A8b."""
    _, tool, wait = await _setup(db, status="verifying")
    await _bind(db, tool, await _credential(db))
    [late] = await worker.claim_due_waits(db, TEST_TENANT_ID)
    row = await _reload(db, wait)
    row.lease_until = utc_now_naive() - timedelta(seconds=1)
    await db.commit()
    [current] = await worker.claim_due_waits(db, TEST_TENANT_ID)
    assert current.token != late.token

    async with TestSession() as other:
        assert await worker.finish_check(other, late, worker.CheckOutcome()) is None

    kept = await _reload(db, wait)
    assert (kept.status, kept.lease_token) == ("verifying", current.token)
    assert woken == []
    async with TestSession() as other:
        await worker.finish_check(other, current, worker.CheckOutcome())
    assert (await _reload(db, wait)).status == "released"
    assert woken == [wait.conversation_id]


async def test_a_check_request_during_the_check_keeps_the_wait_verifying(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """A request that arrives while the job checks is not lost: the wait is checked again."""
    _, tool, wait = await _setup(db, status="verifying")
    real = worker.current_requirements

    async def connect_meanwhile(*args: Any) -> worker.CheckOutcome:
        outcome = await real(*args)
        async with TestSession() as other:
            await _bind(other, tool, await _credential(other))
            await request_checks(other, {wait.id})
            await other.commit()
        return outcome

    monkeypatch.setattr(worker, "current_requirements", connect_meanwhile)
    await _tick()
    again = await _reload(db, wait)
    assert (again.status, again.check_seq, again.lease_token) == ("verifying", 1, None)

    monkeypatch.setattr(worker, "current_requirements", real)
    await _tick()
    assert (await _reload(db, wait)).status == "released"
    assert woken == [wait.conversation_id]


async def test_a_resolved_retry_wait_continues_under_a_new_lease(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The submission under the new lease is tested with P10."""
    submitted: list[UUID] = []

    async def submission(_db: Any, _context: Any, _claimed: Any, token: UUID) -> None:
        submitted.append(token)

    monkeypatch.setattr(worker, "submit_continuation", submission)
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    await _bind(db, tool, await _credential(db))
    failed = await _input(db, conversation_id)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed is not None
    await conversation_run_service.transition_run(db, claimed.run, "failed")
    claimed.input.status = "failed"
    await db.commit()
    wait = await _wait(
        db,
        conversation_id,
        [_missing(tool)],
        kind="retry",
        input_id=failed.id,
        source_run_id=claimed.run.id,
        status="verifying",
        submit_failures=2,
    )
    [mine] = await worker.claim_due_waits(db, TEST_TENANT_ID)
    await worker.process_claimed_wait(mine)

    moved = await _reload(db, wait)
    assert (moved.status, moved.submit_failures) == ("continuing", 0)
    assert moved.lease_token not in (None, mine.token)
    assert moved.lease_until is not None and moved.lease_until > utc_now_naive()
    assert submitted == [moved.lease_token]


async def test_a_removed_or_optional_tool_releases_the_wait(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A25: the requirement list comes from the agent's current configuration."""
    conversation_id, tool, wait = await _setup(db, status="verifying")
    await db.execute(delete(AgentToolLink).where(AgentToolLink.tool_id == tool.id))
    await db.commit()
    await _tick()
    assert (await _reload(db, wait)).status == "released"

    optional = await _tool(db, conversation_id, "billing_lookup")
    second = await _wait(db, conversation_id, [_missing(optional)], status="verifying")
    link = await db.scalar(select(AgentToolLink).where(AgentToolLink.tool_id == optional.id))
    assert link is not None
    link.required = False
    await db.commit()
    await _tick()
    assert (await _reload(db, second)).status == "released"
    assert woken == [conversation_id, conversation_id]


async def test_a_newly_required_unconnected_tool_joins_the_requirements(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A25: connected the first tool, but the agent now also needs another one."""
    conversation_id, tool, wait = await _setup(db, status="verifying")
    await _bind(db, tool, await _credential(db))
    added = await _tool(db, conversation_id, "billing_lookup")

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "unresolved")
    assert [item["resource"]["id"] for item in done.requirements] == [str(added.id)]
    assert woken == []


async def test_a_finished_target_supersedes_the_wait(db: AsyncSession) -> None:
    """2-5 target check: the input left the queue, or a newer run follows the failed one."""
    conversation_id, _, wait = await _setup(db, status="verifying")
    queued = await db.get_one(ConversationRunInput, wait.input_id)
    queued.status = "canceled"
    await db.commit()

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"


async def test_a_newer_run_after_the_failed_one_supersedes_a_retry_wait(
    db: AsyncSession,
) -> None:
    """2-5 target check: the failed run is no longer the conversation's latest (p2 2-4)."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    failed = await _input(db, conversation_id)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed is not None
    await conversation_run_service.transition_run(db, claimed.run, "failed")
    claimed.input.status = "failed"
    await db.commit()
    wait = await _wait(
        db,
        conversation_id,
        [_missing(tool)],
        kind="retry",
        input_id=failed.id,
        source_run_id=claimed.run.id,
        status="verifying",
    )
    conversation = await db.get_one(Conversation, conversation_id)
    newer = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=OWNER,
        source="chat",
        input_preview="stop and do this",
    )
    await conversation_run_service.transition_run(db, newer, "running", worker_instance_id="w")
    await conversation_run_service.transition_run(db, newer, "completed")
    await db.commit()

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"


async def test_a_conversation_moved_to_another_agent_supersedes_the_wait(
    db: AsyncSession,
) -> None:
    conversation_id, _, wait = await _setup(db, status="verifying")
    other = await db.get_one(Conversation, await seed_conversation_with_agent())
    conversation = await db.get_one(Conversation, conversation_id)
    conversation.agent_id = other.agent_id
    await db.commit()

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"


async def test_a_wait_not_due_yet_or_still_leased_is_not_claimed(db: AsyncSession) -> None:
    """2-5 claim: ``available_at`` reached and the lease free or run out."""
    _, _, later = await _setup(db, status="verifying")
    row = await _reload(db, later)
    row.available_at = utc_now_naive() + timedelta(seconds=30)
    await db.commit()
    assert await worker.claim_due_waits(db, TEST_TENANT_ID) == []

    _, _, wait = await _setup(db, status="verifying")
    [first] = await worker.claim_due_waits(db, TEST_TENANT_ID)
    assert first.id == wait.id
    assert await worker.claim_due_waits(db, TEST_TENANT_ID) == []


async def test_a_protected_conversation_supersedes_the_wait(db: AsyncSession) -> None:
    conversation_id, _, wait = await _setup(db, status="verifying")
    queued = await db.get_one(ConversationRunInput, wait.input_id)
    policy = GatePolicy(tenant_id=TEST_TENANT_ID, mode="enforce", configured_mode="enforce")
    queued.admission_policy_snapshot = policy.to_snapshot()
    queued.admission_policy_version = policy.version
    queued.admission_inspection_status = "complete"
    queued.admission_detector_version = policy.detector_version
    await db.commit()

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"


async def test_a_lost_membership_supersedes_the_wait(db: AsyncSession) -> None:
    _, _, wait = await _setup(db, status="verifying")
    await db.execute(
        delete(OrganizationMember).where(
            OrganizationMember.user_id == TEST_USER_ID, OrganizationMember.org_id == TEST_ORG_ID
        )
    )
    await db.commit()

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"


async def _member(db: AsyncSession) -> OrgContext:
    user = User(id=uuid4(), email=f"{uuid4().hex}@test.com", name="Owner", is_active=True)
    db.add(user)
    await db.flush()
    db.add(TenantMember(tenant_id=TEST_TENANT_ID, user_id=user.id))
    db.add(OrganizationMember(org_id=TEST_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=user.id))
    await db.commit()
    return OrgContext(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=user.id)


@pytest.fixture
def act_as(test_app: FastAPI) -> Iterator[Any]:
    def switch(context: OrgContext) -> None:
        async def user() -> CurrentUser:
            return CurrentUser(id=context.user_id, email="owner@test.com", name="Owner")

        async def org() -> OrgContext:
            return context

        test_app.dependency_overrides[get_current_user] = user
        test_app.dependency_overrides[get_org_context] = org

    saved = dict(test_app.dependency_overrides)
    yield switch
    test_app.dependency_overrides.clear()
    test_app.dependency_overrides.update(saved)


def _owner_repair(tool: Tool, credential_id: UUID | None, owner: UUID) -> dict[str, Any]:
    return requirements.requirement(
        reason="expired",
        resource_type="tool",
        resource_id=tool.id,
        resource_name=tool.name,
        subject_user_id=owner,
        requester_user_id=TEST_USER_ID,
        connect_kind="api_key",
        credential_id=credential_id,
        tool_names=[tool.name],
    )


async def test_the_owner_fixing_the_shared_account_wakes_the_requesters_wait(
    client: AsyncClient,
    db: AsyncSession,
    act_as: Any,
    monkeypatch: pytest.MonkeyPatch,
    woken: list[UUID],
) -> None:
    """2-A10: the requester talks to the owner's agent, whose tool runs on the owner's
    shared account. The owner's credential change reaches the wait through its credential
    id, and the check then releases the requester's question."""
    await seed_conversation_with_agent()
    owner = await _member(db)
    shared = await _credential(db, user_id=owner.user_id, status="auth_needed")
    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()
    agent = Agent(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=owner.user_id,
        name="Owner Agent",
        system_prompt="x",
        model_id=model.id,
        identity_mode="per_user",
    )
    tool = Tool(
        user_id=owner.user_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="crm_lookup",
        parameters={},
        credential_mode="shared",
        credential_definition_key="http_bearer",
        credential_id=shared.id,
    )
    db.add_all([agent, tool])
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, required=True))
    conversation = Conversation(
        agent_id=agent.id,
        title="Shared",
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_name_snapshot=agent.name,
        last_activity_at=utc_now_naive(),
    )
    db.add(conversation)
    await db.commit()
    allowed = (
        *runnable(agent, account=TEST_USER_ID),
        (f"user:{TEST_USER_ID}", "can_use", f"tool:{tool.id}"),
    )
    service = g01_enforce(monkeypatch, *allowed)
    wait = await _wait(db, conversation.id, [_owner_repair(tool, shared.id, owner.user_id)])
    assert wait.requirements[0]["reason"] == "owner_repair"
    monkeypatch.setattr(runtime, "_current", None)

    act_as(owner)
    response = await client.patch(
        f"/api/credentials/{shared.id}",
        headers={"If-Match": etag(shared.updated_at)},
        json={"status": "active"},
    )

    assert response.status_code == 200
    assert (await _reload(db, wait)).status == "verifying"
    monkeypatch.setattr(runtime, "_current", service)
    await _tick()
    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "dispatched")
    assert woken == [conversation.id]


async def test_the_owner_replacing_their_own_shared_key_releases_their_wait(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """C05/S10, 1-A17, 2-A10: the owner's question waits on their own shared key that is
    turned off. The card replaces that key's value in place (no personal key, which the
    shared tool cannot take): the check releases the question once, no credential is left
    unused and the tool keeps its shared key."""
    conversation_id = await seed_conversation_with_agent()
    shared = await _credential(db, status="disabled")
    conversation = await db.get_one(Conversation, conversation_id)
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="crm_lookup",
        parameters={},
        credential_mode="shared",
        credential_definition_key="http_bearer",
        credential_id=shared.id,
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=conversation.agent_id, tool_id=tool.id, required=True))
    await db.commit()
    item = requirements.requirement(
        reason="expired",
        resource_type="tool",
        resource_id=tool.id,
        resource_name=tool.name,
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="api_key",
        credential_id=shared.id,
        definition_key="http_bearer",
        tool_names=[tool.name],
    )
    wait = await _wait(db, conversation_id, [item])

    response = await client.patch(
        f"/api/credentials/{shared.id}",
        headers={"If-Match": etag(shared.updated_at)},
        json={"data": {"token": "new-secret"}, "status": "active"},
    )

    assert response.status_code == 200, response.text
    assert (await _reload(db, wait)).status == "verifying"
    await _tick()
    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "dispatched")
    assert woken == [conversation_id]
    async with TestSession() as fresh:
        keys = (await fresh.scalars(select(Credential.id))).all()
        bindings = (await fresh.scalars(select(ResourceCredentialBinding.id))).all()
        mounted = await fresh.get_one(Tool, tool.id)
        opened = await tenant_encryption.open_payload(
            await fresh.get_one(Credential, shared.id), db=fresh
        )
    assert (keys, bindings, mounted.credential_id) == ([shared.id], [], shared.id)
    assert opened == {"token": "new-secret"}


async def test_a_failed_check_request_keeps_the_credential_response(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D6: the check request runs after the commit; its failure is only logged."""
    _, tool, wait = await _setup(db)
    credential = await _credential(db)

    async def broken(*_: object) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr("app.services.tool_connection_waits.request_checks", broken)
    response = await client.put(
        f"/api/credential-bindings/tool/{tool.id}", json={"credential_id": str(credential.id)}
    )

    assert response.status_code == 200
    assert response.json()["credential_id"] == str(credential.id)
    assert (await _reload(db, wait)).status == "waiting"
    binding = await db.scalar(
        select(ResourceCredentialBinding).where(ResourceCredentialBinding.resource_id == tool.id)
    )
    assert binding is not None


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_skill_credential_binding_save_asks_for_a_check(
    client: AsyncClient, db: AsyncSession
) -> None:
    """D6: the skill credential binding save is a check request site."""
    _, _, wait = await _setup(db)
    skill = Skill(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        name="crm-report",
        slug=f"crm-report-{uuid4().hex[:8]}",
        kind="package",
        size_bytes=0,
        credential_requirements=[
            {
                "key": "crm_login",
                "definition_key": "http_bearer",
                "required": True,
                "label": "CRM",
                "fields": ["token"],
                "injection": "env",
                "scope": "user",
                "env_map": {"CRM_TOKEN": "token"},
            }
        ],
    )
    db.add(skill)
    await db.commit()
    credential = await _credential(db)

    response = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str(credential.id)},
    )

    assert response.status_code == 200
    assert (await _reload(db, wait)).status == "verifying"


async def _subagent_tool(
    db: AsyncSession,
    conversation_id: UUID,
    *,
    link_required: bool = True,
    owner: UUID = TEST_USER_ID,
    identity_mode: str = "per_user",
) -> Tool:
    """A required per-user tool of a subagent linked to the conversation's agent."""
    conversation = await db.get_one(Conversation, conversation_id)
    parent = await db.get_one(Agent, conversation.agent_id)
    child = Agent(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=owner,
        name="Researcher",
        system_prompt="x",
        model_id=parent.model_id,
        identity_mode=identity_mode,
    )
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="child_crm",
        parameters={},
        credential_mode="per_user",
        credential_definition_key="http_bearer",
    )
    db.add_all([child, tool])
    await db.flush()
    db.add(AgentToolLink(agent_id=child.id, tool_id=tool.id, required=True))
    db.add(
        AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id, required=link_required)
    )
    await db.commit()
    return tool


async def test_a_subagents_required_tool_keeps_the_wait_until_it_is_connected(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A7, 2-A25: a run start resolves the required subagent's tools too, so the check
    rebuilds the requirements over the whole run tree."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _subagent_tool(db, conversation_id)
    wait = await _wait(db, conversation_id, [_missing(tool)], status="verifying")

    await _tick()

    kept = await _reload(db, wait)
    assert (kept.status, kept.last_outcome) == ("waiting", "unresolved")
    assert [item["resource"]["id"] for item in kept.requirements] == [str(tool.id)]
    assert woken == []

    await _bind(db, tool, await _credential(db))
    await request_checks(db, {wait.id})
    await db.commit()
    await _tick()
    assert (await _reload(db, wait)).status == "released"
    assert woken == [conversation_id]


async def test_a_subagent_is_checked_under_its_own_run_identity(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """The check plans each subagent as the start does (``derive_child_agent_run_identity``):
    its own agent id and run source, and its own credential subject when it is fixed."""
    conversation_id = await seed_conversation_with_agent()
    await _subagent_tool(db, conversation_id, identity_mode="fixed")
    planned: list[Any] = []
    plan = worker.plan_authorized_runtime

    async def spy(agent: Agent, **kwargs: Any) -> Any:
        planned.append((agent.id, kwargs["identity"], kwargs.get("root", True)))
        return await plan(agent, **kwargs)

    monkeypatch.setattr(worker, "plan_authorized_runtime", spy)
    await _wait(db, conversation_id, [], status="verifying")

    await _tick()

    [(_, root, root_flag), (child_id, child, child_flag)] = planned
    assert (root_flag, child_flag) == (True, False)
    assert root.source == AgentRunSource.CHAT
    assert (child.agent_id, child.source, child.identity_mode) == (
        child_id,
        AgentRunSource.SUBAGENT,
        "fixed",
    )
    assert child.caller_user_id == root.caller_user_id == TEST_USER_ID


async def test_a_subagent_linked_as_optional_does_not_hold_the_wait(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """A child's links are required only when its parent link is (readiness)."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _subagent_tool(db, conversation_id, link_required=False)
    wait = await _wait(db, conversation_id, [_missing(tool)], status="verifying")

    await _tick()

    assert (await _reload(db, wait)).status == "released"
    assert woken == [conversation_id]


async def test_a_newly_required_tool_bound_to_an_expired_credential_joins_the_requirements(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-5 ``auth_needed`` is unresolved, and a newly required unconnected item is added,
    whether or not the wait stored it before (2-A25)."""
    conversation_id, tool, wait = await _setup(db, status="verifying")
    await _bind(db, tool, await _credential(db))
    added = await _tool(db, conversation_id, "billing_lookup")
    expired = await _credential(db, status="auth_needed")
    await _bind(db, added, expired)

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "unresolved")
    [item] = done.requirements
    assert item["resource"]["id"] == str(added.id)
    assert (item["reason"], item["connect"]["credential_id"]) == ("expired", str(expired.id))
    assert woken == []


async def _skill(db: AsyncSession, conversation_id: UUID) -> Skill:
    """A skill of the conversation's agent that needs the user's CRM login."""
    conversation = await db.get_one(Conversation, conversation_id)
    skill = Skill(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        name="crm-report",
        slug=f"crm-report-{uuid4().hex[:8]}",
        kind="package",
        size_bytes=0,
        credential_requirements=[
            {
                "key": "crm_login",
                "definition_key": "http_bearer",
                "required": True,
                "label": "CRM",
                "fields": ["token"],
                "injection": "env",
                "scope": "user",
                "env_map": {"CRM_TOKEN": "token"},
            }
        ],
    )
    db.add(skill)
    await db.flush()
    db.add(AgentSkillLink(agent_id=conversation.agent_id, skill_id=skill.id))
    await db.commit()
    return skill


def _skill_missing(skill: Skill) -> dict[str, Any]:
    return requirements.requirement(
        reason="missing",
        resource_type="skill",
        resource_id=skill.id,
        resource_name=skill.name,
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="binding",
    )


@pytest.mark.usefixtures("legacy_skill_policy")
async def test_a_skill_wait_is_released_only_with_its_credential_binding(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """3-A17 (checked in P9): a skill needs its skill credential binding."""
    conversation_id = await seed_conversation_with_agent()
    skill = await _skill(db, conversation_id)
    wait = await _wait(db, conversation_id, [_skill_missing(skill)], status="verifying")

    await _tick()
    kept = await _reload(db, wait)
    assert (kept.status, kept.last_outcome) == ("waiting", "unresolved")
    assert [item["resource"]["id"] for item in kept.requirements] == [str(skill.id)]

    response = await client.put(
        f"/api/skills/{skill.id}/credential-bindings/crm_login",
        json={"credential_id": str((await _credential(db)).id)},
    )
    assert response.status_code == 200
    await _tick()
    assert (await _reload(db, wait)).status == "released"
    assert woken == [conversation_id]


async def test_a_scope_upgrade_needs_the_stored_scope_to_cover_the_requested_one(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-5: a bound credential whose stored scope lacks the requested one is not resolved."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    narrow = await _credential(db, values={"token": "crm-secret", "scope": "read"})
    await _bind(db, tool, narrow)
    upgrade = requirements.requirement(
        reason="scope_upgrade",
        resource_type="tool",
        resource_id=tool.id,
        resource_name=tool.name,
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="oauth",
        credential_id=narrow.id,
        scope="read write",
        tool_names=[tool.name],
    )
    wait = await _wait(db, conversation_id, [upgrade], status="verifying")

    await _tick()
    kept = await _reload(db, wait)
    assert (kept.status, kept.last_outcome) == ("waiting", "unresolved")
    assert kept.requirements[0]["reason"] == "scope_upgrade"

    wide = await _credential(db, values={"token": "crm-secret", "scope": "write read"})
    binding = await db.scalar(
        select(ResourceCredentialBinding).where(ResourceCredentialBinding.resource_id == tool.id)
    )
    assert binding is not None
    binding.credential_id = wide.id
    await db.commit()
    await request_checks(db, {wait.id})
    await db.commit()
    await _tick()
    assert (await _reload(db, wait)).status == "released"
    assert woken == [conversation_id]


async def test_transient_trouble_outside_the_tool_check_counts_toward_check_unavailable(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """2-A19c: the skill check losing its database, then the wait user's lookup losing
    the authorization service, are transient like a provider outage: the third in a row
    returns the wait to waiting with ``check_unavailable``."""
    conversation_id = await seed_conversation_with_agent()
    skill = await _skill(db, conversation_id)
    wait = await _wait(db, conversation_id, [_skill_missing(skill)], status="verifying")

    async def lost(*_: object, **__: object) -> list[str]:
        raise OperationalError("select", {}, ConnectionError("server closed the connection"))

    monkeypatch.setattr(credential_requirements, "list_bindings", lost)
    await _tick()
    once = await _reload(db, wait)
    assert (once.status, once.transient_streak, once.lease_token) == ("verifying", 1, None)
    assert once.available_at > utc_now_naive()

    async def authz_down(*_: object) -> OrgContext:
        raise AuthzUnavailable("check")

    monkeypatch.setattr(worker, "resolve_conversation_actor", authz_down)
    for streak in (2, 3):
        await _make_due(db, wait)
        await _tick()
        assert (await _reload(db, wait)).transient_streak == streak

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "check_unavailable")
    assert [item["resource"]["id"] for item in done.requirements] == [str(skill.id)]
    assert woken == []


async def test_an_authorization_outage_in_the_plan_counts_toward_check_unavailable(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """2-A19c: the planner and the actor lookup report an authorization outage as the
    ``authz_unavailable`` error (503); that is transient trouble, not "not connected"."""
    conversation_id = await seed_conversation_with_agent()
    skill = await _skill(db, conversation_id)
    wait = await _wait(db, conversation_id, [_skill_missing(skill)], status="verifying")

    async def planner_down(*_: object, **__: object) -> object:
        raise denials.authz_unavailable()

    monkeypatch.setattr(worker, "plan_authorized_runtime", planner_down)
    await _tick()
    once = await _reload(db, wait)
    assert (once.status, once.transient_streak, once.last_outcome) == ("verifying", 1, None)

    async def actor_down(*_: object) -> OrgContext:
        raise denials.authz_unavailable()

    monkeypatch.setattr(worker, "resolve_conversation_actor", actor_down)
    for streak in (2, 3):
        await _make_due(db, wait)
        await _tick()
        assert (await _reload(db, wait)).transient_streak == streak

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "check_unavailable")
    assert [item["resource"]["id"] for item in done.requirements] == [str(skill.id)]
    assert woken == []


async def test_creating_a_personal_key_asks_my_waits_for_a_check(
    client: AsyncClient, db: AsyncSession
) -> None:
    """D6: the key save (``POST /api/credentials``) is a check request site."""
    _, _, wait = await _setup(db)

    response = await client.post(
        "/api/credentials",
        json={"definition_key": "http_bearer", "name": "CRM key", "data": {"token": "t"}},
    )

    assert response.status_code == 201, response.text
    asked = await _reload(db, wait)
    assert (asked.status, asked.check_seq) == ("verifying", 1)


async def test_the_leader_runs_the_check_job_every_five_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2-5: a leader job on a 5-second interval, one run at a time."""
    scheduler = AsyncIOScheduler(jobstores={"default": MemoryJobStore()})
    scheduler.start(paused=True)
    try:
        monkeypatch.setattr(job, "get_scheduler", lambda: scheduler)
        for name in dir(scheduler_runtime):
            if name.startswith("register_") and name != "register_tool_connection_wait_job":
                monkeypatch.setattr(scheduler_runtime, name, lambda: None)
        monkeypatch.setattr(scheduler_runtime, "cleanup_skill_runtime_roots", lambda: None)

        scheduler_runtime._register_leader_jobs()

        [registered] = scheduler.get_jobs()
        assert registered.func is scheduler_runtime.run_leader_scheduler_job
        assert registered.args == (LeaderSchedulerJobId.TOOL_CONNECTION_WAIT_CHECK,)
        assert registered.trigger.interval == timedelta(seconds=5)
        assert registered.coalesce and registered.max_instances == 1

        check = AsyncMock()
        monkeypatch.setattr(scheduler_runtime, "check_due_tool_connection_waits", check)
        monkeypatch.setattr(
            scheduler_runtime, "scheduler_leader_is_healthy", AsyncMock(return_value=True)
        )
        await registered.func(*registered.args)
        check.assert_awaited_once()
    finally:
        scheduler.shutdown(wait=False)
