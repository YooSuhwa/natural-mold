"""The wait card's GET, check and cancel calls and the snapshot's connectionWaits (2-7, API)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer
from app.authz.org_context import OrgContext
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.snapshot import protect_snapshot
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser, get_current_user, get_org_context
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.tool_connection_wait import ToolConnectionWait
from app.models.user import User
from app.rate_limit import limiter
from app.routers import tool_connection_waits as wait_routes
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.services import ag_ui_deferred_delivery as delivery
from app.services import conversation_run_queue_service, conversation_run_service
from app.services import tool_connection_waits as wait_service
from app.services.ag_ui_snapshot import load_ag_ui_snapshot
from app.services.tool_connection_wait_store import set_requirements
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_tool_connection_wait_submission_p10 import _server_run_id

pytestmark = pytest.mark.asyncio

OWNER = unit_context(TEST_USER_ID)


def _requirement(credential_id: UUID) -> dict[str, Any]:
    return requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Docs",
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="oauth",
        credential_id=credential_id,
    )


async def _input(
    db: AsyncSession, conversation_id: UUID, text: str = "summarize the docs"
) -> ConversationRunInput:
    queued = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=f"request-{uuid4()}",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": text}]},
        attachment_ids=[uuid4()],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    return queued


async def _failed_run(db: AsyncSession, conversation_id: UUID) -> ConversationRun:
    conversation = await db.get_one(Conversation, conversation_id)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,  # type: ignore[arg-type]
        context=OWNER,
        source="chat",
        input_preview="x",
    )
    await conversation_run_service.transition_run(db, run, "failed")
    await db.commit()
    return run


async def _wait(
    db: AsyncSession,
    conversation_id: UUID,
    *,
    kind: str = "input",
    input_id: UUID | None = None,
    source_run_id: UUID | None = None,
    user_id: UUID = TEST_USER_ID,
    items: list[dict[str, Any]] | None = None,
    **values: Any,
) -> ToolConnectionWait:
    conversation = await db.get_one(Conversation, conversation_id)
    if kind != "checkpoint" and input_id is None:
        input_id = (await _input(db, conversation_id)).id
    if kind != "input" and source_run_id is None:
        source_run_id = (await _failed_run(db, conversation_id)).id
    wait = ToolConnectionWait(
        id=uuid4(),
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,
        user_id=user_id,
        target_kind=kind,
        input_id=input_id,
        source_run_id=source_run_id,
        slots=[] if kind == "checkpoint" else None,
        **values,
    )
    db.add(wait)
    await set_requirements(db, wait, items or [])
    await db.commit()
    return wait


def _path(conversation_id: UUID, wait_id: UUID, action: str = "") -> str:
    suffix = f"/{action}" if action else ""
    return f"/api/conversations/{conversation_id}/tool-connection-waits/{wait_id}{suffix}"


async def _calls(client: AsyncClient, conversation_id: UUID, wait_id: UUID) -> list[int]:
    return [
        (await client.get(_path(conversation_id, wait_id))).status_code,
        (await client.post(_path(conversation_id, wait_id, "check"))).status_code,
        (await client.post(_path(conversation_id, wait_id, "cancel"))).status_code,
    ]


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    calls: list[UUID] = []

    async def spy(conversation_id: UUID) -> None:
        calls.append(conversation_id)

    monkeypatch.setattr(wait_routes, "dispatch_next_for_conversation", spy)
    return calls


async def _member(db: AsyncSession, tenant_id: UUID, org_id: UUID) -> OrgContext:
    user = User(id=uuid4(), email=f"{uuid4().hex}@test.com", name="Other", is_active=True)
    db.add(user)
    await db.flush()
    if await db.get(Tenant, tenant_id) is None:
        db.add(
            Tenant(
                id=tenant_id,
                name="Other company",
                slug=f"other-{tenant_id.hex[:8]}",
                secrets_namespace=f"tenants/{tenant_id}",
            )
        )
        await db.flush()
        db.add(Organization(id=org_id, tenant_id=tenant_id, name="Other", slug="other"))
        await db.flush()
    db.add(TenantMember(tenant_id=tenant_id, user_id=user.id))
    db.add(OrganizationMember(org_id=org_id, tenant_id=tenant_id, user_id=user.id))
    await db.commit()
    return OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=user.id)


@pytest.fixture
def act_as(test_app: FastAPI) -> Iterator[Any]:
    def switch(context: OrgContext) -> None:
        async def user() -> CurrentUser:
            return CurrentUser(id=context.user_id, email="other@test.com", name="Other")

        async def org() -> OrgContext:
            return context

        test_app.dependency_overrides[get_current_user] = user
        test_app.dependency_overrides[get_org_context] = org

    saved = dict(test_app.dependency_overrides)
    yield switch
    test_app.dependency_overrides.clear()
    test_app.dependency_overrides.update(saved)


async def test_the_owner_reads_the_wait_with_public_requirements(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id = await seed_conversation_with_agent()
    item = _requirement(uuid4())
    wait = await _wait(db, conversation_id, items=[item], status="waiting")

    response = await client.get(_path(conversation_id, wait.id))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body == {
        "wait_id": str(wait.id),
        "target_kind": "input",
        "status": "waiting",
        "continuation": None,
        "last_outcome": None,
        "continuation_run_id": None,
        "requirements": [
            requirements.to_public(item, viewer_user_id=TEST_USER_ID, can_view_config=False)
        ],
        "expires_at": body["expires_at"],
        "input_text": None,
        "check_requested": False,
    }
    assert "subject_user_id" not in body["requirements"][0]


async def test_someone_elses_or_rolled_back_wait_is_not_found(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id = await seed_conversation_with_agent()
    other = await _member(db, TEST_TENANT_ID, TEST_ORG_ID)
    theirs = await _wait(db, conversation_id, user_id=other.user_id, status="waiting")
    rolled_back = await _wait(db, conversation_id, status="released", continuation="rolled_back")

    assert await _calls(client, conversation_id, theirs.id) == [404, 404, 404]
    assert await _calls(client, conversation_id, rolled_back.id) == [404, 404, 404]
    assert await _calls(client, conversation_id, uuid4()) == [404, 404, 404]
    await db.refresh(theirs)
    assert (theirs.status, theirs.check_seq) == ("waiting", 0)


@pytest.mark.parametrize("company", ["same", "other"])
async def test_another_user_gets_not_found(
    client: AsyncClient, db: AsyncSession, act_as: Any, company: str
) -> None:
    """2-A14 (API half): a colleague and a user of another company both get 404."""
    conversation_id = await seed_conversation_with_agent()
    wait = await _wait(db, conversation_id, status="waiting")
    if company == "same":
        stranger = await _member(db, TEST_TENANT_ID, TEST_ORG_ID)
    else:
        stranger = await _member(db, uuid4(), uuid4())
    act_as(stranger)

    assert await _calls(client, conversation_id, wait.id) == [404, 404, 404]
    await db.refresh(wait)
    assert (wait.status, wait.check_seq) == ("waiting", 0)


@pytest.mark.parametrize(
    ("kind", "status", "restored"),
    [
        ("input", "canceled", True),
        ("input", "expired", True),
        ("input", "waiting", False),
        ("input", "superseded", False),
        ("retry", "superseded", True),
        ("retry", "canceled", False),
        ("retry", "expired", False),
    ],
)
async def test_the_sent_text_comes_back_only_when_the_card_restores_it(
    client: AsyncClient, db: AsyncSession, kind: str, status: str, restored: bool
) -> None:
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id, "the question I sent")
    wait = await _wait(db, conversation_id, kind=kind, input_id=sent.id, status=status)

    body = (await client.get(_path(conversation_id, wait.id))).json()

    assert body["input_text"] == ("the question I sent" if restored else None)


async def test_a_protected_conversation_keeps_the_sent_text_and_requirements(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The card call shows no more than the protected snapshot does (2-5)."""
    conversation_id = await seed_conversation_with_agent()
    ended = await _wait(db, conversation_id, items=[_requirement(uuid4())], status="canceled")
    waiting = await _wait(db, conversation_id, items=[_requirement(uuid4())], status="waiting")

    async def enforced(*_args: object) -> GatePolicy:
        return GatePolicy(tenant_id=TEST_TENANT_ID, mode="enforce")

    monkeypatch.setattr(wait_service, "conversation_output_policy", enforced)

    bodies = [
        (await client.get(_path(conversation_id, ended.id))).json(),
        (await client.get(_path(conversation_id, waiting.id))).json(),
        (await client.post(_path(conversation_id, waiting.id, "check"))).json(),
    ]

    assert [(body["input_text"], body["requirements"]) for body in bodies] == [(None, [])] * 3


async def test_check_wakes_a_waiting_wait_now(client: AsyncClient, db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    later = utc_now_naive() + timedelta(minutes=5)
    wait = await _wait(
        db, conversation_id, status="waiting", check_seq=2, transient_streak=2, available_at=later
    )
    before = utc_now_naive()

    response = await client.post(_path(conversation_id, wait.id, "check"))

    assert response.status_code == 202
    assert response.json()["status"] == "verifying"
    await db.refresh(wait)
    assert (wait.status, wait.check_seq, wait.transient_streak) == ("verifying", 3, 0)
    assert before <= wait.available_at <= utc_now_naive()


@pytest.fixture
def limited(test_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The rate limiter on, and the acting caller's context on the request as the real
    dependency puts it there (the limiter's caller key reads it)."""

    def act(context: OrgContext) -> None:
        async def user() -> CurrentUser:
            return CurrentUser(id=context.user_id, email="caller@test.com", name="Caller")

        async def org(request: Request) -> OrgContext:
            request.state.org_context = context
            return context

        test_app.dependency_overrides[get_current_user] = user
        test_app.dependency_overrides[get_org_context] = org

    saved = dict(test_app.dependency_overrides)
    limiter.reset()
    monkeypatch.setattr(limiter, "enabled", True)
    yield act
    limiter.reset()
    test_app.dependency_overrides.clear()
    test_app.dependency_overrides.update(saved)


async def test_check_requests_are_limited_per_caller_across_their_waits(
    client: AsyncClient, db: AsyncSession, limited: Any
) -> None:
    """2-5: a check request makes its wait due now and starts its transient count over, so
    each caller gets 30 a minute for all of their waits together. The one over the limit
    changes nothing; another member of the company keeps their own count."""
    conversation_id = await seed_conversation_with_agent()
    first = await _wait(db, conversation_id, status="waiting")
    second = await _wait(db, conversation_id, status="waiting")
    stranger = await _member(db, TEST_TENANT_ID, TEST_ORG_ID)
    limited(OWNER)

    accepted = [
        (await client.post(_path(conversation_id, wait.id, "check"))).status_code
        for wait in (first, second) * 15
    ]
    over = await client.post(_path(conversation_id, first.id, "check"))

    assert accepted == [202] * 30
    assert over.status_code == 429
    await db.refresh(first)
    await db.refresh(second)
    assert (first.check_seq, second.check_seq) == (15, 15)
    limited(stranger)
    assert (await client.post(_path(conversation_id, first.id, "check"))).status_code == 404


async def test_check_keeps_a_continuing_waits_submission_spacing(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A20e."""
    conversation_id = await seed_conversation_with_agent()
    later = utc_now_naive() + timedelta(seconds=60)
    wait = await _wait(
        db,
        conversation_id,
        kind="retry",
        status="continuing",
        transient_streak=1,
        available_at=later,
    )

    for _ in range(2):
        assert (await client.post(_path(conversation_id, wait.id, "check"))).status_code == 202

    await db.refresh(wait)
    assert (wait.status, wait.check_seq, wait.transient_streak) == ("continuing", 2, 0)
    assert wait.available_at == later


async def test_check_leaves_a_finished_wait_alone(client: AsyncClient, db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    wait = await _wait(db, conversation_id, status="released", continuation="dispatched")
    available = wait.available_at

    response = await client.post(_path(conversation_id, wait.id, "check"))

    assert (response.status_code, response.json()["status"]) == (202, "released")
    await db.refresh(wait)
    assert (wait.status, wait.check_seq, wait.available_at) == ("released", 0, available)


async def test_cancel_ends_an_input_wait_with_its_input_and_resumes_the_queue(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id, "held question")
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["input_text"]) == (
        "canceled",
        "held question",
    )
    await db.refresh(wait)
    await db.refresh(sent)
    assert (wait.status, sent.status, sent.revision) == ("canceled", "canceled", 2)
    assert woken == [conversation_id]


async def test_cancel_ends_a_continuing_retry_wait_only(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    conversation_id = await seed_conversation_with_agent()
    failed = await _input(db, conversation_id)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed is not None and claimed.input.id == failed.id
    await conversation_run_service.transition_run(db, claimed.run, "failed")
    failed.status = "failed"
    await db.commit()
    revision = failed.revision
    wait = await _wait(db, conversation_id, kind="retry", input_id=failed.id, status="continuing")

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert (response.status_code, response.json()["status"]) == (200, "canceled")
    await db.refresh(wait)
    await db.refresh(failed)
    assert (wait.status, failed.status, failed.revision) == ("canceled", "failed", revision)
    assert woken == [conversation_id]


async def test_cancel_after_the_wait_finished_changes_nothing(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(
        db, conversation_id, input_id=sent.id, status="released", continuation="dispatched"
    )

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert (response.status_code, response.json()["status"]) == (200, "released")
    await db.refresh(sent)
    assert (sent.status, sent.revision) == ("pending", 1)
    assert woken == []


async def test_cancel_with_an_archived_agent_ends_only_the_wait(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A20g (API part)."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="verifying")
    conversation = await db.get_one(Conversation, conversation_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    agent.archived_at, agent.archived_by = utc_now_naive(), TEST_USER_ID
    await db.commit()

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert (response.status_code, response.json()["status"]) == (200, "canceled")
    await db.refresh(sent)
    assert (sent.status, sent.revision) == ("pending", 1)
    assert woken == []


async def _interrupted_run(db: AsyncSession, conversation_id: UUID) -> ConversationRun:
    conversation = await db.get_one(Conversation, conversation_id)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,  # type: ignore[arg-type]
        context=OWNER,
        source="chat",
        input_preview="x",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="w")
    await conversation_run_service.transition_run(db, run, "interrupted", interrupt_id="auth-1")
    await db.commit()
    return run


def _auth_interrupt(state: MessagesState) -> dict[str, Any]:
    interrupt(
        {
            "type": "auth_required",
            "reason": "auth_needed",
            "items": [
                {
                    "resource_type": "mcp_server",
                    "resource_id": str(UUID(int=7)),
                    "resource_name": "Docs",
                    "tool_names": ["search_docs"],
                    "fixable_by": "me",
                    "connect": {"kind": "oauth"},
                }
            ],
            "allowed_decisions": ["respond"],
            "attempt": 1,
        }
    )
    return {}


async def _paused_on_auth(
    db: AsyncSession, conversation_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> tuple[ConversationRun, str, list[UUID]]:
    """An interrupted web chat run paused on a real ``auth_required`` interrupt; the resume
    runs the server would launch."""
    saver = InMemorySaver()
    monkeypatch.setattr(checkpointer, "_checkpointer", saver)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    launched: list[UUID] = []

    async def launch(run_id: UUID) -> None:
        launched.append(run_id)

    monkeypatch.setattr(delivery, "dispatch_ag_ui_run", launch)
    run = await _interrupted_run(db, conversation_id)
    graph = (
        StateGraph(MessagesState)
        .add_node("guard", _auth_interrupt)
        .add_edge(START, "guard")
        .add_edge("guard", END)
        .compile(checkpointer=saver)
    )
    paused = await graph.ainvoke(
        {"messages": []},
        {"configurable": run_configurable(str(conversation_id), run.id, TEST_TENANT_ID)},
    )
    (asked,) = paused["__interrupt__"]
    run.interrupt_id = asked.id
    await db.commit()
    return run, asked.id, launched


async def _resume_children(db: AsyncSession, run_id: UUID) -> list[ConversationRun]:
    return list(
        await db.scalars(
            select(ConversationRun)
            .where(ConversationRun.parent_run_id == run_id)
            .execution_options(populate_existing=True)
        )
    )


@pytest.mark.parametrize("status", ["waiting", "verifying", "continuing"])
async def test_cancel_ends_a_checkpoint_waits_run_with_the_wait(
    client: AsyncClient,
    db: AsyncSession,
    woken: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    """3-A18: the card's "작업 취소" cancels the interrupted run, the way its own cancel
    answer does (the server sends it under the wait's run ID), and the wait ends canceled
    in that transaction, a ``continuing`` one too."""
    conversation_id = await seed_conversation_with_agent()
    run, asked, launched = await _paused_on_auth(db, conversation_id, monkeypatch)
    run_id = run.id
    wait = await _wait(db, conversation_id, kind="checkpoint", source_run_id=run_id, status=status)
    wait.slots = [{"interrupt_id": asked, "auth_request_id": None, "attempt": 1}]
    if status == "continuing":
        wait.lease_token, wait.lease_until = uuid4(), utc_now_naive() + timedelta(seconds=60)
    await db.commit()
    wait_id = wait.id

    response = await client.post(_path(conversation_id, wait_id, "cancel"))

    assert (response.status_code, response.json()["status"]) == (200, "canceled")
    (resumed,) = await _resume_children(db, run_id)
    assert (resumed.source, resumed.parent_run_id) == ("resume", run_id)
    assert (resumed.metadata_json or {})["resume_decisions"] == [
        {"interrupt_id": asked, "kind": "auth_required", "decision": "cancel", "attempt": 1}
    ]
    receipt = await db.scalar(
        select(AgUiCommandReceipt.public_run_id).where(
            AgUiCommandReceipt.conversation_id == conversation_id
        )
    )
    assert receipt == _server_run_id(wait_id)
    assert launched == [resumed.id]
    assert woken == []

    again = await client.post(_path(conversation_id, wait_id, "cancel"))
    assert (again.status_code, again.json()["status"]) == (200, "canceled")
    assert len(await _resume_children(db, run_id)) == 1


async def test_cancel_of_an_ended_checkpoint_wait_answers_its_state(
    client: AsyncClient, db: AsyncSession, woken: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """data "API": a checkpoint wait that already ended is answered as it is (200); its run
    is not canceled."""
    conversation_id = await seed_conversation_with_agent()
    run, asked, launched = await _paused_on_auth(db, conversation_id, monkeypatch)
    run_id = run.id
    wait = await _wait(
        db,
        conversation_id,
        kind="checkpoint",
        source_run_id=run_id,
        status="released",
        continuation="awaiting_other_slots",
    )
    wait.slots = [{"interrupt_id": asked, "auth_request_id": None, "attempt": 1}]
    await db.commit()

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert (response.status_code, response.json()["status"]) == (200, "released")
    assert await _resume_children(db, run_id) == [] and launched == []
    await db.refresh(run)
    assert run.status == "interrupted"


async def test_cancel_of_a_checkpoint_wait_whose_run_moved_on_ends_the_wait_only(
    client: AsyncClient, db: AsyncSession, woken: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot's interrupt is no longer pending at its attempt (the run was asked again):
    nothing is left to cancel in the run, so only the wait ends."""
    conversation_id = await seed_conversation_with_agent()
    run, asked, launched = await _paused_on_auth(db, conversation_id, monkeypatch)
    run_id = run.id
    wait = await _wait(
        db, conversation_id, kind="checkpoint", source_run_id=run_id, status="waiting"
    )
    wait.slots = [{"interrupt_id": asked, "auth_request_id": None, "attempt": 2}]
    await db.commit()

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert (response.status_code, response.json()["status"]) == (200, "canceled")
    assert await _resume_children(db, run_id) == [] and launched == []


async def test_cancel_while_the_checkpoint_cannot_be_read_changes_nothing(
    client: AsyncClient, db: AsyncSession, woken: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run cannot be canceled while its checkpoint is unreadable: 503 to try again, and
    the wait still waits (ending it alone would leave the run interrupted, 3-A18). The code
    is the one the run's card answers by cancelling with its own answer (2-A21)."""
    conversation_id = await seed_conversation_with_agent()
    run, asked, _launched = await _paused_on_auth(db, conversation_id, monkeypatch)
    run_id = run.id
    wait = await _wait(
        db, conversation_id, kind="checkpoint", source_run_id=run_id, status="waiting"
    )
    wait.slots = [{"interrupt_id": asked, "auth_request_id": None, "attempt": 1}]
    await db.commit()

    def unavailable() -> Any:
        raise ConnectionError("checkpoint store down")

    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", unavailable)

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert response.status_code == 503
    assert response.json()["error"]["code"] == (
        "TOOL_CONNECTION_WAIT_CHECKPOINT_CANCEL_UNAVAILABLE"
    )
    await db.refresh(wait)
    assert wait.status == "waiting"
    assert await _resume_children(db, run_id) == []


async def test_cancel_with_an_archived_agent_ends_a_checkpoint_wait_only(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A20g: the run cannot go on, so the wait ends and the run stays as it is."""
    conversation_id = await seed_conversation_with_agent()
    run = await _interrupted_run(db, conversation_id)
    wait = await _wait(db, conversation_id, kind="checkpoint", source_run_id=run.id)
    conversation = await db.get_one(Conversation, conversation_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    agent.archived_at, agent.archived_by = utc_now_naive(), TEST_USER_ID
    await db.commit()

    response = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert (response.status_code, response.json()["status"]) == (200, "canceled")
    await db.refresh(run)
    assert run.status == "interrupted"
    assert woken == []


async def _snapshot_waits(conversation_id: UUID) -> list[dict[str, Any]]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.agent_runtime.checkpointer.get_checkpointer", InMemorySaver)
        return await _load_snapshot_waits(conversation_id)


async def _load_snapshot_waits(conversation_id: UUID) -> list[dict[str, Any]]:
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        snapshot = await load_ag_ui_snapshot(db, conversation, OWNER)
    return snapshot.model_dump(by_alias=True, mode="json").get("connectionWaits", [])


async def test_the_snapshot_lists_the_viewers_current_and_recent_waits(
    db: AsyncSession,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    other = await _member(db, TEST_TENANT_ID, TEST_ORG_ID)
    item = _requirement(uuid4())
    active = await _wait(db, conversation_id, items=[item], status="waiting")
    recent = await _wait(
        db, conversation_id, kind="retry", status="superseded", last_outcome="unresolved"
    )
    await _wait(
        db, conversation_id, status="canceled", updated_at=utc_now_naive() - timedelta(hours=25)
    )
    await _wait(db, conversation_id, status="released", continuation="rolled_back")
    await _wait(db, conversation_id, user_id=other.user_id, status="waiting")

    listed = await _snapshot_waits(conversation_id)

    assert listed == [
        {
            "waitId": str(active.id),
            "targetKind": "input",
            "status": "waiting",
            "continuation": None,
            "lastOutcome": None,
            "sourceRunId": None,
            "inputId": str(active.input_id),
            "continuationRunId": None,
            "requirements": [
                requirements.to_public(item, viewer_user_id=TEST_USER_ID, can_view_config=False)
            ],
            "checkRequested": False,
            "slots": [],
        },
        {
            "waitId": str(recent.id),
            "targetKind": "retry",
            "status": "superseded",
            "continuation": None,
            "lastOutcome": "unresolved",
            "sourceRunId": str(recent.source_run_id),
            "inputId": str(recent.input_id),
            "continuationRunId": None,
            "requirements": [],
            "checkRequested": False,
            "slots": [],
        },
    ]
    assert "subject_user_id" not in listed[0]["requirements"][0]


async def test_a_snapshot_without_waits_has_no_wait_list() -> None:
    conversation_id = await seed_conversation_with_agent()
    assert await _snapshot_waits(conversation_id) == []


async def test_a_protected_snapshot_does_not_show_waits() -> None:
    thread = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee0"
    snapshot = AgUiSnapshot.model_validate(
        {
            "threadId": thread,
            "connection": {"requirements": [{"resource": {"name": "Docs"}}]},
            "connectionWaits": [
                {"waitId": str(uuid4()), "targetKind": "input", "status": "waiting"}
            ],
        }
    )

    protected = await protect_snapshot(snapshot, GatePolicy(tenant_id=uuid4(), mode="enforce"))

    assert protected.connection_waits == [] and protected.connection is None
    assert "connectionWaits" not in protected.model_dump(by_alias=True)
