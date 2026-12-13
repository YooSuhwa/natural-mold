"""Cleanup and expiry of tool connection waits, and the rollback command (2-5, rollout).

The waits are inserted directly (they are created in P11). The check job's cycle, the
input-cancel path, the wait API and the snapshot are real; the queue wake-up is a spy.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import JsonValue
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.dependencies import CurrentUser
from app.models.agent import AGENT_RUNTIME_PROFILE_SKILL_BUILDER, Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.tool_connection_wait import ToolConnectionWait
from app.models.user import User
from app.schemas.conversation_gate import WEB_PUBLISHED_KEY
from app.services import agent_purge_cleanup, conversation_run_service
from app.services import tool_connection_wait_cleanup as cleanup
from app.services import tool_connection_wait_worker as worker
from app.services.agent_purge_service import purge_agent
from app.services.agent_purge_types import AgentPurgeCommand
from tests.agent_purge_cleanup_cases import RecordingSaver
from tests.agent_purge_service_cases import grant_test_org_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_tool_connection_wait_api_p8 import (
    OWNER,
    _input,
    _interrupted_run,
    _path,
    _snapshot_waits,
    _wait,
)
from tests.test_tool_connection_wait_submission_p10 import (
    _drop_membership,
    _failed,
    _publish_web_policy,
)

pytestmark = pytest.mark.asyncio

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_tool_connection_waits.py"
_spec = importlib.util.spec_from_file_location("release_tool_connection_waits", _SCRIPT)
assert _spec and _spec.loader
release_script = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = release_script
_spec.loader.exec_module(release_script)


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    calls: list[UUID] = []

    async def healthy() -> bool:
        return True

    async def spy(conversation_id: UUID) -> None:
        calls.append(conversation_id)

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", healthy)
    monkeypatch.setattr(job, "_last_tenant", None)
    monkeypatch.setattr(worker, "dispatch_next_for_conversation", spy)
    return calls


def _past() -> Any:
    return utc_now_naive() - timedelta(seconds=1)


async def _tick() -> None:
    await job.check_due_tool_connection_waits()


async def _reload(db: AsyncSession, row: Any) -> Any:
    """Also after a rollback of ``db`` expired ``row``."""
    return await db.get_one(type(row), inspect(row).identity, populate_existing=True)


async def _archive(db: AsyncSession, conversation_id: UUID) -> None:
    conversation = await db.get_one(Conversation, conversation_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    agent.archived_at, agent.archived_by = utc_now_naive(), TEST_USER_ID
    await db.commit()


async def test_an_expired_input_wait_cancels_its_input_and_gives_the_text_back(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A11 (input)."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id, "draft the weekly report")
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting", expires_at=_past())

    await _tick()

    assert (await _reload(db, wait)).status == "expired"
    queued = await _reload(db, sent)
    assert (queued.status, queued.revision) == ("canceled", 2)
    body = (await client.get(_path(conversation_id, wait.id))).json()
    assert (body["status"], body["input_text"]) == ("expired", "draft the weekly report")
    assert woken == [conversation_id]


def _endings(caplog: pytest.LogCaptureFixture, wait_id: UUID) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith(f"metric=tool_connection_wait_ended wait_id={wait_id} ")
    ]


async def test_an_expired_input_wait_is_counted_once_as_expired_in_the_rollout_metrics(
    db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Rollout 관찰 지표: the expiry cancels the input (which cancels its waits) before it
    writes ``expired``; the wait still ends once, as expired, not also as canceled."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id, "draft the weekly report")
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting", expires_at=_past())
    wait_id = wait.id
    caplog.set_level(logging.INFO)

    await _tick()

    assert (await _reload(db, wait)).status == "expired"
    [ended] = _endings(caplog, wait_id)
    assert ended.startswith(
        f"metric=tool_connection_wait_ended wait_id={wait_id} kind=input status=expired "
        "continuation=None held_s="
    )


async def test_an_ending_that_is_rolled_back_is_not_counted_in_the_rollout_metrics(
    db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Rollout 관찰 지표: an ending written to the database and then rolled back did not
    happen; only the ending that is committed is counted."""
    conversation_id = await seed_conversation_with_agent()
    wait = await _wait(db, conversation_id, status="waiting")
    wait_id = wait.id
    caplog.set_level(logging.INFO)

    wait.status = "superseded"
    await db.flush()
    await db.rollback()
    assert _endings(caplog, wait_id) == []

    wait = await _reload(db, wait)
    wait.status = "canceled"
    await db.commit()
    [ended] = _endings(caplog, wait_id)
    assert ended.startswith(
        f"metric=tool_connection_wait_ended wait_id={wait_id} kind=input status=canceled "
    )


async def test_an_expired_retry_wait_ends_and_frees_the_queue(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A11 (retry): the failed input stays as it is."""
    conversation_id = await seed_conversation_with_agent()
    failed, run_id = await _failed(db, conversation_id)
    wait = await _wait(
        db,
        conversation_id,
        kind="retry",
        input_id=failed.id,
        source_run_id=run_id,
        status="waiting",
        expires_at=_past(),
    )

    await _tick()

    assert (await _reload(db, wait)).status == "expired"
    assert (await _reload(db, failed)).status == "failed"
    assert woken == [conversation_id]


async def test_an_expired_checkpoint_wait_leaves_the_run_interrupted(db: AsyncSession) -> None:
    """2-A11 (checkpoint)."""
    conversation_id = await seed_conversation_with_agent()
    run = await _interrupted_run(db, conversation_id)
    wait = await _wait(
        db,
        conversation_id,
        kind="checkpoint",
        source_run_id=run.id,
        status="waiting",
        expires_at=_past(),
    )

    await _tick()

    assert (await _reload(db, wait)).status == "expired"
    assert (await _reload(db, run)).status == "interrupted"


async def test_a_wait_not_expired_yet_stays(db: AsyncSession, woken: list[UUID]) -> None:
    conversation_id = await seed_conversation_with_agent()
    wait = await _wait(
        db, conversation_id, status="waiting", expires_at=utc_now_naive() + timedelta(minutes=1)
    )

    await _tick()

    assert (await _reload(db, wait)).status == "waiting"
    assert woken == []


async def test_cleanup_skips_continuing_and_leased_waits(db: AsyncSession) -> None:
    """2-5: a submission decides a ``continuing`` wait; a live lease is the job's."""
    conversation_id = await seed_conversation_with_agent()
    later = utc_now_naive() + timedelta(seconds=60)
    continuing = await _wait(
        db,
        conversation_id,
        kind="retry",
        status="continuing",
        expires_at=_past(),
        available_at=later,
    )
    leased = await _wait(
        db,
        conversation_id,
        status="verifying",
        expires_at=_past(),
        lease_token=uuid4(),
        lease_until=later,
    )

    await _tick()

    assert (await _reload(db, continuing)).status == "continuing"
    assert (await _reload(db, leased)).status == "verifying"


async def test_a_waiting_wait_whose_target_ended_is_superseded(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-5 cleanup: the input left the queue another way, or a run follows the failed one."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    input_wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")
    retry_wait = await _wait(db, conversation_id, kind="retry", status="waiting")
    sent.status = "canceled"
    conversation = await db.get_one(Conversation, conversation_id)
    newer = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,  # type: ignore[arg-type]
        context=OWNER,
        source="chat",
        input_preview="a newer question",
    )
    await db.commit()
    assert newer.id != retry_wait.source_run_id

    await _tick()

    assert (await _reload(db, input_wait)).status == "superseded"
    assert (await _reload(db, retry_wait)).status == "superseded"
    assert woken == [conversation_id, conversation_id]


async def test_a_wait_a_job_leased_after_the_cleanup_read_it_is_left_to_the_job(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-5 cleanup: a wait ends only while its lease is free, also when a job leased it
    between the cleanup's read and its lock; the job's check decides, the input stays."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting", expires_at=_past())
    wait_id = wait.id
    [ending] = [
        found
        for found in await cleanup.cleanup_candidates(db, TEST_TENANT_ID)
        if found.id == wait_id
    ]
    leased = await _reload(db, wait)
    leased.status, leased.lease_token = "verifying", uuid4()
    leased.lease_until = utc_now_naive() + timedelta(seconds=60)
    await db.commit()

    await cleanup.end_wait(ending)

    assert (await _reload(db, wait)).status == "verifying"
    assert (await _reload(db, sent)).status == "pending"
    assert woken == []


async def test_waiting_waits_of_a_chat_protected_since_are_superseded(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A19b, 2-5 cleanup: the company published its web input policy after the waits
    began; both end at once and the queue runs again, the input still queued."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    input_wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")
    retry_wait = await _wait(db, conversation_id, kind="retry", status="waiting")
    await _publish_web_policy(db)

    await _tick()

    assert (await _reload(db, input_wait)).status == "superseded"
    assert (await _reload(db, retry_wait)).status == "superseded"
    assert (await _reload(db, sent)).status == "pending"
    assert woken == [conversation_id, conversation_id]


async def test_a_waiting_wait_of_an_input_admitted_under_a_policy_is_superseded(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-5 cleanup: the input's admission pin protects the conversation."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")
    policy = GatePolicy(tenant_id=TEST_TENANT_ID, mode="enforce", configured_mode="enforce")
    queued = await _reload(db, sent)
    queued.admission_policy_snapshot = policy.to_snapshot()
    queued.admission_policy_version = policy.version
    queued.admission_inspection_status = "complete"
    queued.admission_detector_version = policy.detector_version
    await db.commit()

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"
    assert woken == [conversation_id]


async def _mark_publication(db: AsyncSession, mark: JsonValue) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**(tenant.settings or {}), WEB_PUBLISHED_KEY: mark}
    await db.commit()


@pytest.mark.parametrize("mark", ["abc", 2, None], ids=["text", "number", "null"])
async def test_a_publication_mark_that_is_not_a_boolean_supersedes_the_chat_waits(
    db: AsyncSession, woken: list[UUID], mark: JsonValue
) -> None:
    """2-5 cleanup: the gate refuses a company whose web publication mark is not a
    boolean as a stale policy, so its web chats are protected and their waits end."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")
    await _mark_publication(db, mark)

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"
    assert woken == [conversation_id]


async def test_a_company_that_has_not_published_keeps_its_chat_waits(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-5 cleanup: an explicit ``false`` mark leaves the web chats open, so their waits
    are not even cleanup candidates."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")
    await _mark_publication(db, False)

    assert await cleanup.cleanup_candidates(db, TEST_TENANT_ID) == []
    await _tick()

    assert (await _reload(db, wait)).status == "waiting"
    assert woken == []


async def test_a_builder_chat_of_a_published_company_is_not_a_candidate(
    db: AsyncSession,
) -> None:
    """The web input policy does not protect a builder chat (the target check keeps it
    open), so the cleanup does not pick its wait up every cycle."""
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get_one(Conversation, conversation_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    agent.runtime_profile = AGENT_RUNTIME_PROFILE_SKILL_BUILDER
    await db.commit()
    wait = await _wait(db, conversation_id, status="waiting")
    await _publish_web_policy(db)

    assert await worker.target_open(db, OWNER, await _reload(db, wait))
    assert await cleanup.cleanup_candidates(db, TEST_TENANT_ID) == []
    await _tick()

    assert (await _reload(db, wait)).status == "waiting"


async def test_a_lost_membership_supersedes_a_waiting_wait_alone(db: AsyncSession) -> None:
    """data "상태 전이": waiting ── membership gone ──▶ superseded before the expiry; the
    input stays as it is."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")
    await _drop_membership(db)

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"
    assert (await _reload(db, sent)).status == "pending"


async def test_a_waiting_wait_with_its_target_open_is_left_alone(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    wait = await _wait(db, conversation_id, status="waiting")
    retry = await _wait(db, conversation_id, kind="retry", status="waiting")

    assert await cleanup.cleanup_candidates(db, retry.tenant_id) == []
    await _tick()

    assert (await _reload(db, wait)).status == "waiting"
    assert (await _reload(db, retry)).status == "waiting"


async def _purge_agent(
    client: AsyncClient, db: AsyncSession, conversation_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Archive and purge the conversation's agent as a company admin does; the purge keeps
    the conversation's history, read from its checkpoint."""
    conversation = await db.get_one(Conversation, conversation_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    agent_id, name = agent.id, agent.name
    await db.commit()
    saver = InMemorySaver()
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"messages": [HumanMessage(id="question", content="hi")]}
    checkpoint["channel_versions"] = {"messages": "1"}
    await saver.aput(
        {"configurable": {"thread_id": str(conversation_id), "checkpoint_ns": ""}},
        checkpoint,
        {"source": "input", "step": 0},
        {"messages": "1"},
    )
    monkeypatch.setattr(agent_purge_cleanup.checkpointer, "get_checkpointer", RecordingSaver)
    await grant_test_org_admin()
    assert (await client.delete(f"/api/agents/{agent_id}")).status_code == 204
    async with TestSession() as purging:
        actor = await purging.get_one(User, TEST_USER_ID)
        receipt = await purge_agent(
            AgentPurgeCommand(
                db=purging,
                actor=CurrentUser(id=actor.id, email=actor.email, name=actor.name),
                agent_id=agent_id,
                confirmation_name=name,
                checkpointer=saver,
            )
        )
    assert receipt.state == "completed"


async def test_a_retry_wait_whose_agent_was_purged_is_superseded(
    client: AsyncClient, db: AsyncSession, woken: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-5 cleanup: a purged agent leaves the conversation with no agent to continue with,
    so its target has ended; the next cycle supersedes the waiting retry wait and wakes the
    queue. A settings test chat has no web chat protection that would end it instead."""
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get_one(Conversation, conversation_id)
    conversation.source = "settings_test"
    await db.commit()
    failed, run_id = await _failed(db, conversation_id)
    wait = await _wait(
        db,
        conversation_id,
        kind="retry",
        input_id=failed.id,
        source_run_id=run_id,
        status="waiting",
    )

    await _purge_agent(client, db, conversation_id, monkeypatch)
    await _tick()

    assert (await _reload(db, wait)).status == "superseded"
    assert woken == [conversation_id]


async def test_an_archived_agents_expired_wait_ends_without_failing_the_cycle(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A20g: only the wait ends, every cycle goes on; the cancel API answers 200."""
    archived = await seed_conversation_with_agent()
    sent = await _input(db, archived)
    expired = await _wait(db, archived, input_id=sent.id, status="waiting", expires_at=_past())
    canceled = await _wait(db, archived, status="waiting")
    await _archive(db, archived)
    other = await seed_conversation_with_agent()
    later = await _wait(db, other, status="waiting", expires_at=_past())

    await _tick()
    await _tick()

    assert (await _reload(db, expired)).status == "expired"
    queued = await _reload(db, sent)
    assert (queued.status, queued.revision) == ("pending", 1)
    assert (await _reload(db, later)).status == "expired"
    assert woken == [other]
    response = await client.post(_path(archived, canceled.id, "cancel"))
    assert (response.status_code, response.json()["status"]) == (200, "canceled")


async def test_a_lost_membership_ends_an_expired_wait_alone(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting", expires_at=_past())
    await _drop_membership(db)

    await _tick()

    assert (await _reload(db, wait)).status == "expired"
    assert (await _reload(db, sent)).status == "pending"


async def _states(
    db: AsyncSession, waits: list[ToolConnectionWait]
) -> list[tuple[str, str | None]]:
    rows = [await _reload(db, wait) for wait in waits]
    return [(row.status, row.continuation) for row in rows]


async def test_the_rollback_command_releases_every_active_wait_and_hides_it(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A23 (server): after the command no wait card is left; inputs and runs stay."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    waits = [
        await _wait(db, conversation_id, input_id=sent.id, status="waiting"),
        await _wait(db, conversation_id, kind="retry", status="verifying"),
        await _wait(
            db,
            conversation_id,
            kind="retry",
            status="continuing",
            lease_token=uuid4(),
            lease_until=utc_now_naive() + timedelta(seconds=60),
        ),
    ]
    run = await _interrupted_run(db, conversation_id)
    waits.append(
        await _wait(db, conversation_id, kind="checkpoint", source_run_id=run.id, status="waiting")
    )
    finished = await _wait(db, conversation_id, kind="retry", status="superseded")
    before = await db.scalar(select(func.count()).select_from(ToolConnectionWait))
    active = await _states(db, waits)

    await release_script._run(release_script._build_parser().parse_args(["--dry-run"]))
    assert await _states(db, waits) == active
    await release_script._run(release_script._build_parser().parse_args([]))

    for wait in waits:
        row = await _reload(db, wait)
        assert (row.status, row.continuation) == ("released", "rolled_back")
        assert (row.lease_token, row.lease_until) == (None, None)
        assert (await client.get(_path(conversation_id, wait.id))).status_code == 404
    assert (await _reload(db, finished)).status == "superseded"
    assert await db.scalar(select(func.count()).select_from(ToolConnectionWait)) == before
    assert [item["waitId"] for item in await _snapshot_waits(conversation_id)] == [str(finished.id)]
    assert (await _reload(db, sent)).status == "pending"
    assert (await db.get_one(ConversationRun, run.id, populate_existing=True)).status == (
        "interrupted"
    )
    assert await cleanup.release_all_waits() == 0
    assert woken == []


async def test_the_rollback_command_ends_an_archived_agents_wait(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    wait = await _wait(db, conversation_id, status="waiting")
    await _archive(db, conversation_id)

    assert await cleanup.release_all_waits() == 1

    row = await _reload(db, wait)
    assert (row.status, row.continuation) == ("released", "rolled_back")
    assert (await db.get_one(ConversationRunInput, row.input_id)).status == "pending"


async def test_the_rollback_command_warns_while_the_wait_flag_is_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Rollout: the wait flag goes off before the command, or new sends wait again; the
    command says so when it still sees the flag on, and says nothing once it is off."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)
    dry_run = release_script._build_parser().parse_args(["--dry-run"])

    with caplog.at_level(logging.WARNING):
        await release_script._run(dry_run)
    assert "tool_connection_wait_enabled is still on" in caplog.text

    caplog.clear()
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    with caplog.at_level(logging.WARNING):
        await release_script._run(dry_run)
    assert "tool_connection_wait_enabled" not in caplog.text
