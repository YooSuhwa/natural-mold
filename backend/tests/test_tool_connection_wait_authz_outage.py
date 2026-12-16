"""An authorization outage while the expiry or the card's cancel takes the conversation lock
(2-5, data "API"): an outage says nothing about whether the conversation can run, so
nothing changes until it is over, and the input stays held meanwhile.

The conversation's agent belongs to another member, so with shared runs enforced the
conversation lock asks OpenFGA whether the user may run it."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.routers import tool_connection_waits as wait_routes
from app.services import conversation_run_queue_service
from app.services import tool_connection_wait_cleanup as cleanup
from app.services.tool_connection_wait_queue import is_held
from tests.authz.authz_service_testkit import RecordingClient
from tests.authz.unit_scope_fixture import ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.test_tool_connection_wait_api_p8 import _input, _path, _requirement, _wait
from tests.test_tool_connection_wait_cleanup_p10 import _past, _reload, _tick, woken  # noqa: F401

pytestmark = pytest.mark.asyncio

AGENT_OWNER = uuid4()

Install = Callable[[AuthzService], AuthzService]


@pytest.fixture
def install(test_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[Install]:
    def _install(service: AuthzService) -> AuthzService:
        test_app.dependency_overrides[get_authz] = lambda: service
        monkeypatch.setattr(runtime, "_current", service)
        return service

    yield _install
    test_app.dependency_overrides.pop(get_authz, None)


@pytest.fixture
def cancel_wakes(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    calls: list[UUID] = []

    async def spy(conversation_id: UUID) -> None:
        calls.append(conversation_id)

    monkeypatch.setattr(wait_routes, "dispatch_next_for_conversation", spy)
    return calls


async def _shared_chat(db: AsyncSession, install: Install) -> tuple[UUID, RecordingClient]:
    conversation_id = await seed_conversation_with_agent()
    await ensure_unit_scope(
        db, CurrentUser(id=AGENT_OWNER, email="agent-owner@test.com", name="Agent owner")
    )
    conversation = await db.get_one(Conversation, conversation_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    agent.user_id = AGENT_OWNER
    agent_id = agent.id
    await db.commit()
    fga = RecordingClient(
        allowed=frozenset({(f"user:{TEST_USER_ID}", "can_run", f"agent:{agent_id}")})
    )
    install(AuthzService(fga, mode="enforce"))  # type: ignore[arg-type]
    return conversation_id, fga


async def _claim(db: AsyncSession, conversation_id: UUID) -> UUID | None:
    with fresh_run_decision_scope():
        claimed = await conversation_run_queue_service.claim_next_input(
            db, conversation_id=conversation_id, context=unit_context(TEST_USER_ID)
        )
    await db.commit()
    return None if claimed is None else claimed.input.id


async def test_an_expiry_during_an_outage_waits_for_it_and_then_cancels_the_input(
    db: AsyncSession, install: Install
) -> None:
    """data expires_at: an expired input wait also cancels its pending input. During the
    outage the wait stays active and holds the input; the first cycle after it expires the
    wait and cancels the input, which no claim then takes."""
    conversation_id, fga = await _shared_chat(db, install)
    sent = await _input(db, conversation_id, "draft the weekly report")
    sent_id = sent.id
    wait = await _wait(
        db,
        conversation_id,
        input_id=sent_id,
        status="waiting",
        expires_at=_past(),
        items=[_requirement(uuid4())],
    )
    fga.unavailable = True

    await _tick()
    await _tick()

    assert (await _reload(db, wait)).status == "waiting"
    assert (await _reload(db, sent)).status == "pending"
    assert await is_held(db, sent_id)

    fga.unavailable = False
    await _tick()

    assert (await _reload(db, wait)).status == "expired"
    assert (await _reload(db, sent)).status == "canceled"
    assert await _claim(db, conversation_id) is None


async def test_a_cancel_during_an_outage_changes_nothing_and_works_after_it(
    client: AsyncClient, db: AsyncSession, install: Install, cancel_wakes: list[UUID]
) -> None:
    """data API cancel: an input wait's cancel cancels its pending input; only a
    conversation that cannot run ends the wait alone. During the outage the cancel is
    refused as unavailable (503) with the wait and the held input as they were; once it is
    over the same cancel ends both."""
    conversation_id, fga = await _shared_chat(db, install)
    sent = await _input(db, conversation_id, "draft the weekly report")
    sent_id = sent.id
    wait = await _wait(
        db, conversation_id, input_id=sent_id, status="waiting", items=[_requirement(uuid4())]
    )
    fga.unavailable = True

    refused = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert refused.status_code == 503
    assert (await _reload(db, wait)).status == "waiting"
    assert (await _reload(db, sent)).status == "pending"
    assert await is_held(db, sent_id)
    assert cancel_wakes == []

    fga.unavailable = False
    canceled = await client.post(_path(conversation_id, wait.id, "cancel"))

    assert canceled.status_code == 200
    assert canceled.json()["status"] == "canceled"
    assert (await _reload(db, sent)).status == "canceled"
    assert await _claim(db, conversation_id) is None


async def test_the_rollback_command_releases_a_wait_during_an_outage(
    db: AsyncSession, install: Install
) -> None:
    """Rollout rollback (2-A23): the command ends every active wait as released, also when
    authorization is down; the input stays as it is for the stage 1 path."""
    conversation_id, fga = await _shared_chat(db, install)
    sent = await _input(db, conversation_id, "draft the weekly report")
    wait = await _wait(
        db,
        conversation_id,
        input_id=sent.id,
        status="waiting",
        items=[_requirement(uuid4())],
    )
    fga.unavailable = True

    assert await cleanup.release_all_waits() == 1

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "rolled_back")
    assert (await _reload(db, sent)).status == "pending"
