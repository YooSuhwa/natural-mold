"""Goal API and committed-run invariants using the private ordinary-chat boundary."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.dependencies import CurrentUser, get_current_user, get_org_context
from app.models.chat_notification_outbox import ChatNotificationOutbox
from app.models.conversation import Conversation
from app.models.conversation_goal import GoalAttempt, GoalTransitionIntent
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.schemas.conversation_scope import ConversationBranchMutation
from app.services import conversation_goal_service as goals
from app.services.artifacts.recorder import ArtifactDeltaRecorder, ArtifactRuntimeContext
from app.services.chat.conversation_mutations import set_active_branch
from app.services.chat_notification_outbox import drain_chat_notification_outbox
from app.services.conversation_goal_worker import capture_new_run, enqueue_reserved_followup
from app.services.conversation_run_queue_claim import claim_next_input
from app.tenancy.limits import reset_cache
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.feature_setting_helpers import enable_company_work_notifications

DEFAULT_FOLLOWUPS = 3

CONDITION = {"kind": "nonempty_file", "logical_path": "comparison.csv"}


@pytest.fixture
def steering(monkeypatch: pytest.MonkeyPatch) -> list[goals.GoalSteerState]:
    state = [goals.GoalSteerState(0, 0, False)]

    async def watermarks(
        db: AsyncSession, conversation_id: UUID, after_sequence: int = 0
    ) -> goals.GoalSteerState:
        return state[0]

    monkeypatch.setattr(goals, "_watermarks", watermarks)
    monkeypatch.setattr(settings, "conversation_goal_org_ids", frozenset({TEST_ORG_ID}))
    return state


@pytest.fixture
async def conversation(db: AsyncSession, steering: list[goals.GoalSteerState]) -> Conversation:
    conversation_id, _ = await seed_artifact_conversation()
    row = await db.get(Conversation, conversation_id)
    assert row
    return row


def _url(conversation: Conversation) -> str:
    return f"/api/conversations/{conversation.id}/goal"


def _body(revision: int = 0, title: str = "업체 비교") -> dict:
    return {"title": title, "criteria": [CONDITION], "expected_revision": revision}


async def _goal(client: AsyncClient, conversation: Conversation) -> dict:
    response = await client.put(_url(conversation), json=_body())
    assert response.status_code == 200, response.text
    return response.json()["goal"]


async def _start(
    db: AsyncSession,
    conversation: Conversation,
    *,
    source: str = "chat",
    parent: ConversationRun | None = None,
) -> ConversationRun:
    run = ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        org_id=conversation.org_id,
        tenant_id=conversation.tenant_id,
        user_id=conversation.user_id,
        run_source="CHAT",
        invoker_type="user",
        source=source,
        status="running",
        is_active=True,
        parent_run_id=parent.id if parent else None,
    )
    db.add(run)
    await db.flush()
    await capture_new_run(db, conversation=conversation, run=run, interrupted_parent=parent)
    await db.commit()
    return run


async def _finish(db: AsyncSession, run: ConversationRun, status: str = "completed") -> None:
    run.status = status
    run.is_active = False
    run.completed_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()


async def _settle(db: AsyncSession, conversation: Conversation, run: ConversationRun) -> None:
    reservation = await goals.evaluate_goal_attempt(db, conversation=conversation, run=run)
    if reservation:
        goal, attempt = reservation
        await enqueue_reserved_followup(db, conversation, goal, attempt)
    await db.commit()


async def _events(db: AsyncSession) -> list[GoalTransitionIntent]:
    return list(await db.scalars(select(GoalTransitionIntent)))


async def test_exhausted_week_denies_goal_creation_and_reserved_followup(
    client: AsyncClient, db: AsyncSession, conversation: Conversation
) -> None:
    member = await db.get_one(OrganizationMember, (conversation.org_id, conversation.user_id))
    member.weekly_spend_limit = Decimal(0)
    await db.commit()
    reset_cache()
    denied = await client.put(_url(conversation), json=_body())
    assert (denied.status_code, denied.json()["error"]["code"]) == (429, "quota_exceeded")
    assert (await client.get(_url(conversation))).json()["goal"] is None
    member.weekly_spend_limit = None
    await db.commit()
    reset_cache()
    await _goal(client, conversation)
    run = await _start(db, conversation)
    member.weekly_spend_limit = Decimal(0)
    await db.commit()
    reset_cache()
    await _finish(db, run)
    await _settle(db, conversation, run)
    goal = (await client.get(_url(conversation))).json()["goal"]
    assert (goal["status"], goal["blocked_reason"]) == ("blocked", "usage_limit")
    assert await db.scalar(select(ConversationRunInput.id)) is None
    reset_cache()


async def test_lifecycle_revision_and_enrollment(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = await db.get(Tenant, conversation.tenant_id)
    assert tenant is not None
    tenant.settings = {"feature_defaults": "legacy"}
    await db.commit()
    url = _url(conversation)
    assert (await client.get(url)).json() == {"enabled": True, "goal": None}
    first = await _goal(client, conversation)
    assert (first["version"], first["revision"], first["status"]) == (1, 1, "active")

    edit = await client.put(url, json=_body(1, "국내 업체만 비교"))
    assert edit.status_code == 200
    second = edit.json()["goal"]
    assert (second["id"], second["version"], second["revision"]) == (first["id"], 2, 2)
    assert (await client.put(url, json=_body(1, "오래된 입력"))).status_code == 409

    for revision, action, status in [
        (2, "pause", "paused"),
        (3, "resume", "active"),
        (4, "cancel", "canceled"),
    ]:
        changed = await client.post(
            f"{url}/actions", json={"expected_revision": revision, "action": action}
        )
        assert changed.status_code == 200, changed.text
        assert (changed.json()["goal"]["status"], changed.json()["goal"]["version"]) == (status, 2)
    assert (
        await client.post(f"{url}/actions", json={"expected_revision": 5, "action": "resume"})
    ).status_code == 409

    monkeypatch.setattr(settings, "conversation_goal_org_ids", frozenset())
    history = await client.get(url)
    assert history.json()["enabled"] is False
    assert history.json()["goal"]["status"] == "canceled"
    assert (await client.put(url, json=_body(5))).status_code == 409


async def test_archived_conversation_keeps_goal_history_read_only(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    created = await _goal(client, conversation)
    conversation.agent_lifecycle_state = "archived"
    await db.commit()
    response = (await client.get(_url(conversation))).json()
    assert response["enabled"] is False
    assert response["goal"]["id"] == created["id"]


async def test_nonordinary_conversation_cannot_accept_goal(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    conversation.source = "trigger"
    await db.commit()
    url = _url(conversation)
    assert (await client.put(url, json=_body())).status_code in (404, 409)
    assert await goals.get_goal(db, conversation) is None


@pytest.mark.parametrize("foreign_scope", ["user", "company"])
async def test_other_private_scope_cannot_read_or_edit(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    foreign_scope: str,
) -> None:
    await _goal(client, conversation)
    if foreign_scope == "user":

        async def foreign_user() -> CurrentUser:
            return CurrentUser(id=other_id, email="unrelated@example.test", name="Other")

        other_id = uuid4()
        monkeypatch.setitem(test_app.dependency_overrides, get_current_user, foreign_user)
    else:
        tenant = Tenant(name="Another", slug="another", secrets_namespace="another")
        db.add(tenant)
        await db.flush()
        org = Organization(tenant_id=tenant.id, name="Another", slug="another")
        db.add(org)
        await db.flush()
        db.add_all(
            [
                TenantMember(tenant_id=tenant.id, user_id=conversation.user_id),
                OrganizationMember(
                    tenant_id=tenant.id, org_id=org.id, user_id=conversation.user_id
                ),
            ]
        )
        await db.commit()

        async def foreign_context() -> OrgContext:
            return OrgContext(org.id, tenant.id, conversation.user_id)

        monkeypatch.setitem(test_app.dependency_overrides, get_org_context, foreign_context)
    url = _url(conversation)
    for response in [
        await client.get(url),
        await client.put(url, json=_body(1, "unrelated")),
        await client.post(url + "/actions", json={"action": "confirm", "expected_revision": 1}),
    ]:
        assert response.status_code == 404
        assert "업체 비교" not in response.text


@pytest.mark.parametrize("missing", [True, False])
async def test_review_is_bound_to_attempt_and_current_evidence(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    missing: bool,
) -> None:
    url = _url(conversation)
    body = _body()
    body["criteria"].append({"kind": "manual", "description": "가격 확인"})
    assert (await client.put(url, json=body)).status_code == 200
    run = await _start(db, conversation)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    folder = tmp_path / "results"
    recorder = await _recorder(conversation, run, folder)
    path = "actual.csv" if missing else "comparison.csv"
    (folder / path).write_bytes(b"company,price\nA,100\n")
    assert await recorder.collect_after_tool_result(tool_name="write_file", tool_call_id="file1")
    await _finish(db, run)
    await _settle(db, conversation, run)
    review = (await client.get(url)).json()["goal"]
    assert review["status"] == "blocked"
    assert review["can_confirm"] is not missing
    payload = {"action": "confirm", "expected_revision": review["revision"]}
    response = await client.post(url + "/actions", json=payload)
    if missing:
        assert review["candidate_paths"] == ["actual.csv"]
        assert response.status_code == 409
        assert (await client.get(url)).json()["goal"]["status"] == "blocked"
        return
    assert response.status_code == 200
    assert (await client.post(url + "/actions", json=payload)).status_code == 409
    result = (await client.get(url)).json()["goal"]
    assert result["status"] == "completed" and not result["can_confirm"]
    assert result["last_evidence"]["checks"][1]["reason"] == "confirmed_by_owner"
    assert len([e for e in await _events(db) if e.kind == "completed"]) == 1


async def test_pending_steer_blocks_old_completion_and_deduplicates_notice(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    steering: list[goals.GoalSteerState],
) -> None:
    await _goal(client, conversation)
    run = await _start(db, conversation)
    steering[0] = goals.GoalSteerState(1, 0, True)
    await _finish(db, run)
    await _settle(db, conversation, run)
    await _settle(db, conversation, run)
    readback = (await client.get(_url(conversation))).json()["goal"]
    assert (readback["status"], readback["blocked_reason"], readback["auto_followups"]) == (
        "blocked",
        "steer_pending",
        0,
    )
    events = await _events(db)
    assert [event.kind for event in events] == ["blocked"]
    assert events[0].run_id == run.id


async def _recorder(
    conversation: Conversation, run: ConversationRun, output_dir: Path
) -> ArtifactDeltaRecorder:
    await asyncio.to_thread(output_dir.mkdir)
    assert conversation.agent_id
    recorder = ArtifactDeltaRecorder(
        session_factory=TestSession,
        context=ArtifactRuntimeContext(
            conversation_id=conversation.id,
            org_context=unit_context(TEST_USER_ID),
            agent_id=conversation.agent_id,
            output_dir=output_dir,
            assistant_msg_id=str(run.id),
        ),
    )
    await recorder.prepare()
    return recorder


@pytest.mark.parametrize("target_changed", ["confirmed_edit", "delivered_steer"])
async def test_return_after_goal_change_opens_only_fresh_followup_evidence(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    steering: list[goals.GoalSteerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_changed: str,
) -> None:
    await _goal(client, conversation)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "store"))
    run = await _start(db, conversation)
    first_dir = tmp_path / "old"
    first = await _recorder(conversation, run, first_dir)
    (first_dir / "comparison.csv").write_text("old results")
    assert await first.collect_after_tool_result(tool_name="write_file", tool_call_id="old")
    if target_changed == "confirmed_edit":
        changed = await client.put(_url(conversation), json=_body(1, "국내 업체만 비교"))
        assert changed.status_code == 200
    else:
        steering[0] = goals.GoalSteerState(1, 1, False)
    expected_version = 2 if target_changed == "confirmed_edit" else 1

    await _finish(db, run)
    await _settle(db, conversation, run)
    await _settle(db, conversation, run)
    queued = (await db.scalars(select(ConversationRunInput))).one()
    assert queued.source == "goal_followup" and queued.status == "pending"
    assert await _events(db) == []
    claim = await claim_next_input(
        db, conversation_id=conversation.id, context=unit_context(TEST_USER_ID)
    )
    assert claim and claim.input.id == queued.id
    await db.commit()
    second_dir = tmp_path / "new"
    second = await _recorder(conversation, claim.run, second_dir)
    (second_dir / "comparison.csv").write_text("fresh results")
    assert await second.collect_after_tool_result(tool_name="write_file", tool_call_id="fresh")
    await _finish(db, claim.run)
    await _settle(db, conversation, claim.run)
    readback = (await client.get(_url(conversation))).json()["goal"]
    assert (readback["version"], readback["status"], readback["auto_followups"]) == (
        expected_version,
        "completed",
        1,
    )
    events = await _events(db)
    assert [(event.kind, event.goal_version, event.run_id) for event in events] == [
        ("completed", expected_version, claim.run.id)
    ]
    check = readback["last_evidence"]["checks"][0]
    artifact_url = f"{_url(conversation)}/artifacts/{check['artifact_id']}"
    download = await client.get(f"{artifact_url}/versions/{check['version_id']}/download")
    assert download.status_code == 200 and download.content == b"fresh results"


async def test_goal_promotes_draft_before_late_cleanup(
    client: AsyncClient, conversation: Conversation
) -> None:
    draft = await client.post(f"/api/agents/{conversation.agent_id}/conversations/draft")
    assert draft.status_code == 201
    url = f"/api/conversations/{draft.json()['id']}"
    accepted = await client.put(f"{url}/goal", json=_body())
    assert accepted.status_code == 200
    assert (await client.delete(url, params={"only_if_draft": "true"})).status_code == 204
    readback = await client.get(f"{url}/goal")
    assert (
        readback.status_code == 200
        and readback.json()["goal"]["id"] == accepted.json()["goal"]["id"]
    )


@pytest.mark.parametrize("source", ["edit", "regenerate"])
async def test_history_change_while_disabled_cannot_revive_old_goal(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    await _goal(client, conversation)
    monkeypatch.setattr(settings, "conversation_goals_enabled", False)
    replacement = await _start(db, conversation, source=source)
    await _finish(db, replacement)
    monkeypatch.setattr(settings, "conversation_goals_enabled", True)
    readback = (await client.get(_url(conversation))).json()["goal"]
    assert (readback["status"], readback["blocked_reason"]) == ("paused", "history_changed")
    assert await db.scalar(select(GoalAttempt.id)) is None


async def test_replayed_terminal_reserves_one_input_and_history_change_revokes_it(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    await _goal(client, conversation)
    run = await _start(db, conversation)
    await _settle(db, conversation, run)
    assert await db.scalar(select(ConversationRunInput.id)) is None
    await _finish(db, run)
    await _settle(db, conversation, run)
    await _settle(db, conversation, run)
    queued = (await db.scalars(select(ConversationRunInput))).one()
    attempt = (await db.scalars(select(GoalAttempt))).one()
    assert (attempt.followup_ordinal, attempt.followup_input_id) == (1, queued.id)
    assert queued.source == "goal_followup" and await _events(db) == []
    assert await goals.verify_goal_followup(db, conversation=conversation, input_id=queued.id)
    await goals.pause_goal_for_history_change(db, conversation)
    await db.commit()
    await db.refresh(queued)
    assert queued.status == "canceled"
    assert not await goals.verify_goal_followup(db, conversation=conversation, input_id=queued.id)
    assert (await client.get(_url(conversation))).json()["goal"][
        "blocked_reason"
    ] == "history_changed"


@pytest.mark.parametrize("new_source", ["chat", "resume"])
async def test_newer_accepted_run_precedes_late_terminal_evaluation(
    db: AsyncSession, client: AsyncClient, conversation: Conversation, new_source: str
) -> None:
    await _goal(client, conversation)
    older = await _start(db, conversation)
    await _finish(db, older, "interrupted" if new_source == "resume" else "completed")
    newer = await _start(
        db, conversation, source=new_source, parent=older if new_source == "resume" else None
    )
    await _settle(db, conversation, older)
    assert (
        await db.scalar(select(GoalAttempt.status).where(GoalAttempt.run_id == older.id))
        == "superseded"
    )
    assert (
        await db.scalar(select(GoalAttempt.status).where(GoalAttempt.run_id == newer.id))
        == "pending"
    )
    assert await _events(db) == []
    assert await db.scalar(select(ConversationRunInput.id)) is None
    assert (await client.get(_url(conversation))).json()["goal"]["status"] == "active"


async def test_queued_user_input_precedes_automatic_continuation(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    await _goal(client, conversation)
    run = await _start(db, conversation)
    db.add(
        ConversationRunInput(
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=conversation.user_id,
            client_request_id="real-user-input",
            source="chat",
            status="pending",
            position=1,
            input_payload={"messages": [{"role": "user", "content": "Pause here"}]},
        )
    )
    await _finish(db, run)
    await _settle(db, conversation, run)
    assert list(await db.scalars(select(ConversationRunInput.source))) == ["chat"]
    assert await db.scalar(select(GoalAttempt.status)) == "superseded"
    assert (await client.get(_url(conversation))).json()["goal"]["auto_followups"] == 0


@pytest.mark.parametrize(
    ("barrier", "reason"), [("approval", "approval_pending"), ("quota", "followup_limit")]
)
async def test_resume_rechecks_open_approval_and_remaining_allowance(
    db: AsyncSession, client: AsyncClient, conversation: Conversation, barrier: str, reason: str
) -> None:
    await _goal(client, conversation)
    url = _url(conversation)
    if barrier == "approval":
        run = await _start(db, conversation)
        await _finish(db, run, "interrupted")
        await _settle(db, conversation, run)
        assert [e.kind for e in await _events(db)] == ["approval_requested"]
    else:
        assert (
            await client.post(f"{url}/actions", json={"expected_revision": 1, "action": "pause"})
        ).status_code == 200
        row = await goals.get_goal(db, conversation)
        assert row
        row.auto_followups = DEFAULT_FOLLOWUPS
        await db.commit()
    revision = (await client.get(url)).json()["goal"]["revision"]
    refused = await client.post(
        f"{url}/actions", json={"expected_revision": revision, "action": "resume"}
    )
    assert refused.status_code == 409 and reason in refused.text
    assert (await client.get(url)).json()["goal"]["revision"] == revision
    assert await db.scalar(select(ConversationRunInput.id)) is None


async def test_completed_goal_pins_verified_version_after_artifact_rewrite(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _goal(client, conversation)
    run = await _start(db, conversation)
    enable_company_work_notifications(monkeypatch)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    output_dir = tmp_path / "results"
    recorder = await _recorder(conversation, run, output_dir)
    original = b"company,price\nA,100\n"
    (output_dir / "comparison.csv").write_bytes(original)
    assert await recorder.collect_after_tool_result(tool_name="write_file", tool_call_id="file1")
    await _finish(db, run)
    await goals.evaluate_goal_attempt(db, conversation=conversation, run=run)
    assert (await db.scalars(select(ChatNotificationOutbox))).one().status == "pending"
    await db.rollback()
    assert not list(await db.scalars(select(ChatNotificationOutbox)))
    assert not await _events(db)
    await db.refresh(conversation)
    await db.refresh(run)
    await _settle(db, conversation, run)
    await _settle(db, conversation, run)
    goal = (await client.get(_url(conversation))).json()["goal"]
    assert goal["status"] == "completed"
    evidence = goal["last_evidence"]["checks"][0]
    assert evidence["passed"] and evidence["version_number"] == 1
    events = await _events(db)
    assert len(events) == 1 and events[0].kind == "completed"
    assert events[0].payload["evidence"]["checks"][0]["version_id"] == evidence["version_id"]
    (output_dir / "comparison.csv").write_bytes(b"company,price\nB,3000\n")
    assert await recorder.collect_after_tool_result(tool_name="edit_file", tool_call_id="file2")
    assert await drain_chat_notification_outbox(db, tenant_id=conversation.tenant_id) == 1
    await db.commit()
    assert await drain_chat_notification_outbox(db, tenant_id=conversation.tenant_id) == 0
    notice = (await client.get("/api/notifications")).json()["items"][0]
    assert notice["kind"] == "chat_goal.completed"
    assert (await client.get(f"/api/notifications/{notice['id']}/result")).content == original
    artifact_url = f"{_url(conversation)}/artifacts/{evidence['artifact_id']}"
    url = f"{artifact_url}/versions/{evidence['version_id']}/download"
    downloaded = await client.get(url)
    assert downloaded.status_code == 200 and downloaded.content == original
    assert (await client.get(url.replace(evidence["version_id"], str(uuid4())))).status_code == 404


async def _act(client: AsyncClient, conversation: Conversation, action: str) -> dict:
    url = _url(conversation)
    goal = (await client.get(url)).json()["goal"]
    response = await client.post(
        f"{url}/actions", json={"expected_revision": goal["revision"], "action": action}
    )
    assert response.status_code == 200, response.text
    return response.json()["goal"]


@pytest.mark.parametrize("initial_status", ["active", "paused"])
async def test_resume_on_different_branch_excludes_prior_partial_evidence(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    initial_status: str,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    body = _body()
    body["criteria"] = [CONDITION, {"kind": "nonempty_file", "logical_path": "sources.txt"}]
    assert (await client.put(_url(conversation), json=body)).status_code == 200
    run = await _start(db, conversation)
    first_dir = tmp_path / "prior"
    recorder = await _recorder(conversation, run, first_dir)
    (first_dir / "comparison.csv").write_bytes(b"company,price\nA,100\n")
    assert await recorder.collect_after_tool_result(tool_name="write_file", tool_call_id="prior")
    await _finish(db, run)
    await _settle(db, conversation, run)
    old = (await client.get(_url(conversation))).json()["goal"]
    assert old["last_evidence"]["progress"] == 1
    if initial_status == "paused":
        assert (await _act(client, conversation, "pause"))["status"] == "paused"

    await set_active_branch(
        db,
        ConversationBranchMutation(
            conversation.id, unit_context(TEST_USER_ID), "another-checkpoint"
        ),
    )
    await db.commit()
    switched = (await client.get(_url(conversation))).json()["goal"]
    assert (switched["version"], switched["status"], switched["last_evidence"]) == (
        old["version"] + 1,
        "paused",
        None,
    )
    await _act(client, conversation, "resume")
    claim = await claim_next_input(
        db, conversation_id=conversation.id, context=unit_context(TEST_USER_ID)
    )
    assert claim
    await db.commit()

    second_dir = tmp_path / "other-branch"
    fresh = await _recorder(conversation, claim.run, second_dir)
    (second_dir / "sources.txt").write_bytes(b"reference on current branch")
    assert await fresh.collect_after_tool_result(tool_name="write_file", tool_call_id="current")
    await _finish(db, claim.run)
    await _settle(db, conversation, claim.run)
    current = (await client.get(_url(conversation))).json()["goal"]
    checks = current["last_evidence"]["checks"]
    assert current["status"] == "active" and [check["passed"] for check in checks] == [False, True]
    assert all(event.kind != "completed" for event in await _events(db))


@pytest.mark.parametrize("ordinal", [1, DEFAULT_FOLLOWUPS])
async def test_repeated_resume_rearms_the_same_unclaimed_input_at_its_original_ordinal(
    db: AsyncSession, client: AsyncClient, conversation: Conversation, ordinal: int
) -> None:
    await _goal(client, conversation)
    run = await _start(db, conversation)
    goal = await goals.get_goal(db, conversation)
    assert goal
    goal.auto_followups = ordinal - 1
    await _finish(db, run)
    await _settle(db, conversation, run)
    queued = (await db.scalars(select(ConversationRunInput))).one()
    original_input = queued.id
    original_revision = queued.revision
    paused = await _act(client, conversation, "pause")
    await db.refresh(queued)
    assert queued.status == "canceled"
    body = {"action": "resume", "expected_revision": paused["revision"]}
    url = f"{_url(conversation)}/actions"
    assert (await client.post(url, json=body)).status_code == 200
    assert (await client.post(url, json=body)).status_code == 409
    await db.refresh(queued)
    assert (queued.id, queued.status, queued.revision) == (
        original_input,
        "pending",
        original_revision + 2,
    )
    assert list(await db.scalars(select(ConversationRunInput.id))) == [original_input]
    receipt = (await db.scalars(select(GoalAttempt))).one()
    assert receipt.followup_ordinal == ordinal and receipt.followup_input_id == original_input
    assert (await client.get(_url(conversation))).json()["goal"]["auto_followups"] == ordinal


@pytest.mark.parametrize("newer_while_paused", [False, True])
async def test_resume_allocates_one_fresh_run_for_latest_ordinary_terminal(
    db: AsyncSession, client: AsyncClient, conversation: Conversation, newer_while_paused: bool
) -> None:
    await _goal(client, conversation)
    predecessor = await _start(db, conversation)
    if newer_while_paused:
        await _act(client, conversation, "pause")
    await _finish(db, predecessor, "failed")
    await _settle(db, conversation, predecessor)
    if newer_while_paused:
        latest = await _start(db, conversation)
        await _finish(db, latest)
    else:
        latest = predecessor
        assert (await client.get(_url(conversation))).json()["goal"][
            "blocked_reason"
        ] == "run_failed"
    resumed = await _act(client, conversation, "resume")
    assert (resumed["status"], resumed["auto_followups"]) == ("active", 1)
    queued = (await db.scalars(select(ConversationRunInput))).one()
    receipt = (
        await db.scalars(select(GoalAttempt).where(GoalAttempt.followup_input_id == queued.id))
    ).one()
    assert receipt.run_id == latest.id and receipt.requires_fresh_run
    assert queued.status == "pending" and receipt.followup_ordinal == 1


async def _save_features(db: AsyncSession, conversation: Conversation, **layers: bool) -> None:
    from app.models.organization import Organization, Tenant

    rows = {
        "company": await db.get(Tenant, conversation.tenant_id),
        "organization": await db.get(Organization, conversation.org_id),
    }
    for layer, value in layers.items():
        row = rows[layer]
        assert row is not None
        row.settings = {**(row.settings or {}), "features": {"chat.goals": value}}
    await db.commit()


async def test_the_goal_setting_turns_goals_on_without_environment_enrollment(
    db: AsyncSession,
    client: AsyncClient,
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_goal_org_ids", frozenset())
    url = _url(conversation)
    assert (await client.get(url)).json()["enabled"] is True
    await _save_features(db, conversation, company=False)
    assert (await client.get(url)).json()["enabled"] is False

    await _save_features(db, conversation, company=True, organization=True)
    assert (await client.get(url)).json()["enabled"] is True
    assert (await client.put(url, json=_body(0))).status_code == 200

    monkeypatch.setattr(settings, "conversation_goals_enabled", False)
    assert (await client.get(url)).json()["enabled"] is False
    assert (await client.put(url, json=_body(1))).status_code == 409


async def test_a_saved_choice_replaces_environment_enrollment(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    url = _url(conversation)
    assert (await client.get(url)).json()["enabled"] is True

    await _save_features(db, conversation, organization=False)
    assert (await client.get(url)).json()["enabled"] is False

    await _save_features(db, conversation, company=True)
    assert (await client.get(url)).json()["enabled"] is False
    await _save_features(db, conversation, organization=True)
    assert (await client.get(url)).json()["enabled"] is True


async def _org_features(db: AsyncSession, conversation: Conversation, **values: str) -> None:
    from pydantic import JsonValue

    from app.models.organization import Organization

    org = await db.get(Organization, conversation.org_id)
    assert org is not None
    stored = (org.settings or {}).get("features")
    features: dict[str, JsonValue] = dict(stored) if isinstance(stored, dict) else {}
    features.update({f"chat.goals.{key}": value for key, value in values.items()})
    org.settings = {**(org.settings or {}), "features": features}
    await db.commit()


async def test_an_organization_lowers_the_followup_and_no_progress_limits(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    await _org_features(db, conversation, max_followups="1", max_no_progress="1")
    limits = await goals.goal_limits(db, conversation)
    assert (limits.followups, limits.no_progress) == (1, 1)

    await _goal(client, conversation)
    url = _url(conversation)
    assert (
        await client.post(f"{url}/actions", json={"expected_revision": 1, "action": "pause"})
    ).status_code == 200
    row = await goals.get_goal(db, conversation)
    assert row
    row.auto_followups = 1
    await db.commit()
    revision = (await client.get(url)).json()["goal"]["revision"]
    refused = await client.post(
        f"{url}/actions", json={"expected_revision": revision, "action": "resume"}
    )
    assert refused.status_code == 409 and "followup_limit" in refused.text


@pytest.mark.parametrize(("used", "reason"), [(0, "no_progress"), (1, "followup_limit")])
async def test_goal_evaluation_stops_before_reserving_another_turn(
    db: AsyncSession, client: AsyncClient, conversation: Conversation, used: int, reason: str
) -> None:
    await _org_features(db, conversation, max_followups="1", max_no_progress="3" if used else "1")
    await _goal(client, conversation)
    run = await _start(db, conversation)
    await _finish(db, run)
    goal = await goals.get_goal(db, conversation)
    assert goal is not None
    goal.auto_followups = used
    await db.commit()

    assert await goals.evaluate_goal_attempt(db, conversation=conversation, run=run) is None
    await db.commit()
    readback = (await client.get(_url(conversation))).json()["goal"]
    assert (readback["status"], readback["blocked_reason"]) == ("blocked", reason)
    assert goal.auto_followups == used


async def test_a_goal_stops_when_its_followups_spent_the_cost_cap(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    from decimal import Decimal

    from app.models.token_usage import TokenUsage

    await _org_features(db, conversation, max_cost_usd="1")
    await _goal(client, conversation)
    run = await _start(db, conversation)
    await _finish(db, run)
    row = await goals.get_goal(db, conversation)
    assert row
    attempt = await db.scalar(select(GoalAttempt).where(GoalAttempt.run_id == run.id))
    assert attempt is not None
    attempt.followup_ordinal = 1
    db.add(
        TokenUsage(
            run_id=run.id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            model_name="m",
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
            estimated_cost=Decimal("1.5"),
        )
    )
    await db.commit()
    assert await goals.followup_spend(db, row) == Decimal("1.5")

    await goals.evaluate_goal_attempt(db, conversation=conversation, run=run)
    await db.commit()
    readback = (await client.get(_url(conversation))).json()["goal"]
    assert (readback["status"], readback["blocked_reason"]) == ("blocked", "cost_limit")


async def test_the_agent_editor_can_keep_goals_off_for_its_conversations(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    from app.models.agent import Agent

    assert (await client.get(_url(conversation))).json()["enabled"] is True
    agent = await db.get(Agent, conversation.agent_id)
    assert agent is not None
    agent.runtime_policy = {"version": 1, "goals": {"enabled": False}}
    await db.commit()
    assert conversation.runtime_policy_snapshot is None
    assert (await client.get(_url(conversation))).json()["enabled"] is False


async def test_goals_turned_off_in_the_settings_stay_off_in_later_conversations(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    from app.schemas.conversation_scope import ConversationPolicyTarget
    from app.services.conversation_runtime_policy import (
        ensure_conversation_runtime_policy,
        snapshot_from_conversation,
    )

    agent_url = f"/api/agents/{conversation.agent_id}"
    off = {"version": 1, "goals": {"enabled": False}}
    saved = await client.put(agent_url, json={"runtime_policy": off})
    assert saved.status_code == 200, saved.text
    assert saved.json()["runtime_policy"]["goals"] == {"enabled": False}
    assert (await client.get(agent_url)).json()["runtime_policy"]["goals"] == {"enabled": False}

    context = OrgContext(
        org_id=conversation.org_id, tenant_id=conversation.tenant_id, user_id=conversation.user_id
    )
    await ensure_conversation_runtime_policy(db, ConversationPolicyTarget(conversation.id, context))
    await db.commit()
    pinned = snapshot_from_conversation(conversation)
    assert pinned is not None and pinned.effective.goals_allowed is False
    assert (await client.get(_url(conversation))).json()["enabled"] is False
    assert (await client.put(_url(conversation), json=_body())).status_code == 409

    on = await client.put(agent_url, json={"runtime_policy": {"version": 1}})
    assert "goals" not in on.json()["runtime_policy"]
    assert (await client.get(_url(conversation))).json()["enabled"] is False


async def test_a_new_agent_can_start_with_goals_off(
    db: AsyncSession, client: AsyncClient, conversation: Conversation
) -> None:
    from app.models.agent import Agent

    agent = await db.get_one(Agent, conversation.agent_id)
    created = await client.post(
        "/api/agents",
        json={
            "name": "목표 없는 에이전트",
            "system_prompt": "도와주세요.",
            "model_id": str(agent.model_id),
            "runtime_policy": {"version": 1, "goals": {"enabled": False}},
        },
    )
    assert created.status_code == 201, created.text
    read = await client.get(f"/api/agents/{created.json()['id']}")
    assert read.json()["runtime_policy"]["goals"] == {"enabled": False}
