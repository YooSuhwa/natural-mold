"""A pending web turn's admission applies only to its original body and destination."""

from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit
from app.conversation_gate.policy import GatePolicy, read_admission_policy
from app.conversation_runs.inbox import (
    UserMessage,
    UserSteer,
    admit_inbox_post,
    inbox_gate_value,
    post_to_inbox,
)
from app.conversation_runs.sources import WebInputPath
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.conversation_run_queue_mutations import delete_pending_input
from app.services.conversation_run_queue_promotion import promote_pending_input
from tests.feature_setting_helpers import company_default_on
from tests.integration._seed import seed_conversation_with_agent
from tests.test_conversation_inbox import OWNER, _message, _run

_MARKER = "queue-editor@example.invalid"


@pytest.fixture(autouse=True)
def _enable_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    company_default_on(monkeypatch)


async def _policy(db: AsyncSession, *, active: bool) -> GatePolicy:
    tenant = await db.get(Tenant, OWNER.tenant_id)
    assert tenant is not None
    config = ConversationGateConfig(
        web_mode="enforce" if active else "off", prohibit_original=active
    )
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: config.model_dump(mode="json"),
        WEB_PUBLISHED_KEY: active,
    }
    await db.commit()
    return await read_admission_policy(db, OWNER.tenant_id)


async def _pending(
    db: AsyncSession,
    conversation_id: UUID,
    policy: GatePolicy,
    *,
    path: WebInputPath = "web_ingress",
) -> ConversationRunInput:
    post = UserMessage(
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id="pending-request",
        input_payload={"messages": [{"role": "user", "id": "message-a", "content": "safe text"}]},
        attachment_ids=[],
        gate_path=path,
    )
    scope, value = inbox_gate_value(post)
    _, proof = await admit(policy, scope, value)
    receipt = await post_to_inbox(db, post, admitted=proof, policy_version=policy.version)
    await db.commit()
    return receipt.queued


@pytest.mark.parametrize(
    ("initial", "status", "reason"),
    [
        ("checked", 422, GateReason.UNSUPPORTED_FIELD),
        ("off", 503, GateReason.ROLLOUT_PAUSED),
        ("legacy", 503, GateReason.ROLLOUT_PAUSED),
    ],
)
async def test_queue_patch_cannot_rewrite_an_admission_or_bypass_new_company_policy(
    db: AsyncSession, client: AsyncClient, initial: str, status: int, reason: GateReason
) -> None:
    conversation_id = await seed_conversation_with_agent()
    policy = await _policy(db, active=initial == "checked")
    row = await _pending(db, conversation_id, policy)
    if initial == "legacy":
        row.admission_policy_version = row.admission_inspection_status = None
        row.admission_detector_version = row.admission_policy_snapshot = None
        await db.commit()
    original = row.input_payload
    original_version = row.admission_policy_version
    await _policy(db, active=initial != "checked")

    response = await client.patch(
        f"/api/conversations/{conversation_id}/run-inputs/{row.id}",
        json={
            "expected_revision": 1,
            "input": {"messages": [{"role": "user", "content": _MARKER}]},
        },
    )

    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == reason
    assert _MARKER not in response.text
    await db.refresh(row)
    assert (row.input_payload, row.revision, row.admission_policy_version) == (
        original,
        1,
        original_version,
    )


@pytest.mark.parametrize(
    ("protected", "status", "reason"),
    [
        ("source", 422, GateReason.UNSUPPORTED_FIELD),
        ("target", 422, GateReason.UNSUPPORTED_FIELD),
        ("current", 503, GateReason.ROLLOUT_PAUSED),
    ],
)
async def test_transfer_to_an_active_run_cannot_reuse_a_different_admission(
    db: AsyncSession, client: AsyncClient, protected: str, status: int, reason: GateReason
) -> None:
    conversation_id = await seed_conversation_with_agent()
    run = await _run(db, conversation_id)
    policy = await _policy(db, active=protected == "source")
    row = await _pending(db, conversation_id, policy)
    policy = await _policy(db, active=True)
    if protected == "target":
        run.metadata_json = {
            **(run.metadata_json or {}),
            ADMISSION_METADATA_KEY: policy.to_snapshot(),
        }
        await db.commit()
    if protected != "current":
        await _policy(db, active=False)

    response = await client.post(
        f"/api/conversations/{conversation_id}/run-inputs/{row.id}/promote",
        json={"expected_revision": 1, "target_run_id": str(run.id)},
    )

    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == reason
    await db.refresh(row)
    assert (row.status, row.revision) == ("pending", 1)
    assert await db.scalar(select(ConversationRunSteer.id)) is None


@pytest.mark.parametrize("sender", ["user", "agent"])
async def test_direct_uninspected_steer_cannot_enter_a_protected_turn(
    db: AsyncSession, sender: str
) -> None:
    target = await seed_conversation_with_agent()
    origin = await seed_conversation_with_agent()
    run = await _run(db, target)
    policy = await _policy(db, active=True)
    run.metadata_json = {**(run.metadata_json or {}), ADMISSION_METADATA_KEY: policy.to_snapshot()}
    await db.commit()
    await _policy(db, active=False)
    post = (
        UserSteer(target, run.id, OWNER, uuid4(), _MARKER)
        if sender == "user"
        else _message(target, origin, _MARKER)
    )

    with pytest.raises(GateRejected) as rejected:
        await admit_inbox_post(db, post)

    assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD
    assert _MARKER not in str(rejected.value)
    assert await db.scalar(select(ConversationRunSteer.id)) is None
    assert await db.scalar(select(ConversationRunInput.id)) is None


async def test_priority_and_cancellation_preserve_the_checked_body(db: AsyncSession) -> None:
    target = await seed_conversation_with_agent()
    policy = await _policy(db, active=True)
    row = await _pending(db, target, policy)
    original = row.input_payload

    await promote_pending_input(
        db, conversation_id=target, input_id=row.id, context=OWNER, expected_revision=1
    )
    await delete_pending_input(
        db, conversation_id=target, input_id=row.id, context=OWNER, expected_revision=2
    )
    await db.refresh(row)

    assert (row.revision, row.priority, row.status) == (3, 100, "canceled")
    assert (row.input_payload, row.admission_policy_version) == (original, policy.version)


async def test_held_legacy_promotion_cannot_cancel_an_active_predecessor(
    db: AsyncSession, client: AsyncClient
) -> None:
    target = await seed_conversation_with_agent()
    run = await _run(db, target)
    row = await _pending(db, target, await _policy(db, active=False))
    await _policy(db, active=True)

    response = await client.post(
        f"/api/conversations/{target}/run-inputs/{row.id}/promote",
        json={"expected_revision": 1},
    )

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == GateReason.ROLLOUT_PAUSED
    await db.refresh(row)
    await db.refresh(run)
    assert (row.status, row.priority, row.revision) == ("pending", 0, 1)
    assert run.cancel_requested_at is None


async def test_checked_run_cannot_echo_a_previous_steer_on_retry(db: AsyncSession) -> None:
    target = await seed_conversation_with_agent()
    run = await _run(db, target)
    post = UserSteer(target, run.id, OWNER, uuid4(), _MARKER)
    first = await admit_inbox_post(db, post)
    await db.commit()
    policy = await _policy(db, active=True)
    run.metadata_json = {**(run.metadata_json or {}), ADMISSION_METADATA_KEY: policy.to_snapshot()}
    await db.commit()
    await _policy(db, active=False)

    with pytest.raises(GateRejected) as rejected:
        await admit_inbox_post(db, post)

    assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD
    assert _MARKER not in str(rejected.value)
    assert list(await db.scalars(select(ConversationRunSteer.id))) == [first.given.id]


async def test_new_web_policy_preserves_nonstandard_queue_edit(
    db: AsyncSession, client: AsyncClient
) -> None:
    target = await seed_conversation_with_agent()
    policy = await _policy(db, active=False)
    conversation = await db.get(Conversation, target)
    assert conversation is not None
    agent = await db.get(Agent, conversation.agent_id)
    assert agent is not None
    agent.runtime_profile = "skill_builder"
    await db.commit()
    row = await _pending(db, target, policy, path="other_web_ingress")
    await _policy(db, active=True)
    response = await client.patch(
        f"/api/conversations/{target}/run-inputs/{row.id}",
        json={
            "expected_revision": 1,
            "input": {"messages": [{"role": "user", "content": "edited"}]},
        },
    )
    assert response.status_code == 200, response.text
    await db.refresh(row)
    assert row.input_payload == {"messages": [{"role": "user", "content": "edited"}]}
