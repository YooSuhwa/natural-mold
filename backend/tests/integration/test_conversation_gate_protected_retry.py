"""An ordinary retry inspects the saved failed turn under the current company policy."""

import asyncio
from collections.abc import Sequence
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from ag_ui.core import RunAgentInput
from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime.identity import make_agent_runtime_name
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.database import tenant_session
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.guardrails.detectors import Finding, detect
from app.guardrails.pinning import admission_policy_for_run
from app.models import Agent, Conversation, ConversationRunInput, Model, Tenant
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    GateMode,
    RequiredDetector,
)
from app.services import ag_ui_submission, ag_ui_web_gate, conversation_run_queue_worker
from app.services.ag_ui_commands import AgUiRunBinding
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import Actor, actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions

_TEXT = "Write to retry-test@example.invalid"


def _publish(
    lab: RlsLab, tenant_id: UUID, mode: GateMode, *, detector: RequiredDetector = "common"
) -> None:
    config = ConversationGateConfig(
        web_mode=mode,
        prohibit_original=mode == "enforce",
        required_detector=detector,
    )
    with lab.admin.begin() as publisher:
        publisher.execute(
            sa.update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(
                settings={
                    SETTINGS_KEY: config.model_dump(mode="json"),
                    WEB_PUBLISHED_KEY: mode != "off",
                },
                updated_at=sa.func.clock_timestamp(),
            )
        )


async def _submit(
    db: AsyncSession, owner: Actor, request_id: str, *, source: UUID | None = None
) -> AgUiRunBinding:
    body: dict[str, object] = {
        "runId": request_id,
        "threadId": str(owner.conversation),
        "messages": [{"id": "original", "role": "user", "content": _TEXT}],
    }
    if source is not None:
        body.update(
            messages=[],
            forwardedProps={"moldy": {"operation": "retry", "retryInputId": str(source)}},
        )
    conversation = await db.get(Conversation, owner.conversation)
    assert conversation is not None
    return await ag_ui_submission.submit_ag_ui_run(
        db,
        request=Request({"type": "http", "headers": []}),
        context=owner.context,
        user=CurrentUser(id=owner.context.user_id, name="Owner", email="owner@example.invalid"),
        conversation=conversation,
        run_input=RunAgentInput.model_validate(body),
        wire_input=body,
    )


@pytest.fixture
def owner(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> Actor:
    owner = actor(lab, lab.tenant_a)
    with lab.admin.begin() as bootstrap:
        agent_id, model_id = bootstrap.execute(
            sa.select(Agent.id, Agent.model_id).where(Agent.user_id == owner.context.user_id)
        ).one()
        bootstrap.execute(
            sa.update(Agent)
            .where(Agent.id == agent_id)
            .values(runtime_name=make_agent_runtime_name(agent_id))
        )
        bootstrap.execute(
            sa.update(Model).where(Model.id == model_id).values(provider="e2e_scripted")
        )
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(conversation_run_queue_worker, "async_session", sessions)
    monkeypatch.setattr(ag_ui_submission, "wake_queued_start", AsyncMock())
    return owner


async def _original(db: AsyncSession, owner: Actor, *, failed: bool = True) -> UUID:
    binding = await _submit(db, owner, "initial-turn")
    assert binding.input_id is not None
    claimed = await claim_next_input(db, context=owner.context, conversation_id=owner.conversation)
    assert claimed is not None and claimed.input.id == binding.input_id
    await transition_run(db, claimed.run, "running", worker_instance_id="test")
    await transition_run(db, claimed.run, "failed" if failed else "completed")
    await db.commit()
    return binding.input_id


async def test_retry_reinspects_the_saved_turn_then_replays_the_same_receipt(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _publish(lab, owner.context.tenant_id, "observe")
    async with tenant_session(owner.context, maker=sessions) as db:
        original = await _original(db, owner)
        _publish(lab, owner.context.tenant_id, "enforce")
        seen = []

        def republish_during_scan(text: str, packs: Sequence[str]) -> list[Finding]:
            assert not db.in_transaction()
            if text == _TEXT:
                if not seen:
                    _publish(lab, owner.context.tenant_id, "enforce")
                seen.append(text)
            return detect(text, packs)

        monkeypatch.setattr(ingress, "detect", republish_during_scan)
        with pytest.raises(GateRejected) as stale:
            await _submit(db, owner, "retry-command", source=original)
        assert stale.value.reason == GateReason.STALE_POLICY
        ids = sa.select(ConversationRunInput.id).where(
            ConversationRunInput.conversation_id == owner.conversation
        )
        receipts = sa.select(AgUiCommandReceipt.input_id).where(
            AgUiCommandReceipt.conversation_id == owner.conversation
        )
        assert (await db.scalars(ids)).all() == (await db.scalars(receipts)).all() == [original]

        bound = await _submit(db, owner, "retry-command", source=original)
        assert bound.input_id is not None and bound.input_id != original and seen == [_TEXT, _TEXT]
        saved = await db.get(ConversationRunInput, bound.input_id)
        previous = await db.get(ConversationRunInput, original)
        assert saved is not None and previous is not None
        assert saved.admission_policy_version != previous.admission_policy_version
        assert saved.admission_inspection_status == "complete" and saved.status == "pending"
        digest_version = await db.scalar(
            sa.select(AgUiCommandReceipt.request_digest_version).where(
                AgUiCommandReceipt.input_id == saved.id
            )
        )
        assert digest_version and digest_version.startswith("tenant-hmac-v1:")
        assert _TEXT in str(previous.input_payload)
        assert saved.input_payload["messages"] == [
            {"id": str(saved.id), "role": "user", "content": "Write to [이메일]"}
        ]
        with monkeypatch.context() as replay:
            offline = Mock(side_effect=TimeoutError)
            replay.setattr(ingress, "detect", offline)
            assert (
                await _submit(db, owner, "retry-command", source=original)
            ).input_id == bound.input_id
            offline.assert_not_called()
        with pytest.raises((AppError, HTTPException)) as duplicate:
            await _submit(db, owner, "another-command", source=original)
        assert _status(duplicate.value) == 409
        assert (
            set((await db.scalars(ids)).all())
            == set((await db.scalars(receipts)).all())
            == {original, bound.input_id}
        )


def _status(error: AppError | HTTPException) -> int:
    return error.status if isinstance(error, AppError) else error.status_code


async def test_only_the_owners_failed_checked_turn_can_be_retried(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _publish(lab, owner.context.tenant_id, "observe")
    async with tenant_session(owner.context, maker=sessions) as source_db:
        original = await _original(source_db, owner, failed=False)
    _publish(lab, owner.context.tenant_id, "enforce")
    other = actor(lab, owner.context.tenant_id)
    monkeypatch.setattr(
        ingress, "detect", Mock(side_effect=AssertionError("ineligible input reached detector"))
    )
    for subject, source, status in (
        (owner, original, 409),
        (other, original, 404),
        (other, uuid4(), 404),
    ):
        async with tenant_session(subject.context, maker=sessions) as db:
            with pytest.raises((AppError, HTTPException)) as denied:
                await _submit(db, subject, "cannot-retry", source=source)
            assert _status(denied.value) == status
            assert not await db.scalar(
                sa.select(AgUiCommandReceipt.input_id).where(
                    AgUiCommandReceipt.public_run_id == "cannot-retry"
                )
            )


async def test_unchecked_source_requires_the_unpublished_compatibility_path(
    lab: RlsLab, owner: Actor, sessions: async_sessionmaker[AsyncSession]
) -> None:
    _publish(lab, owner.context.tenant_id, "off")
    async with tenant_session(owner.context, maker=sessions) as db:
        original = await _original(db, owner)
        # Rows created before i68 carried the receipt and payload but none of the four pin columns.
        await db.execute(
            sa.update(ConversationRunInput)
            .where(ConversationRunInput.id == original)
            .values(
                admission_policy_version=None,
                admission_inspection_status=None,
                admission_detector_version=None,
                admission_policy_snapshot=None,
            )
        )
        await db.commit()
        _publish(lab, owner.context.tenant_id, "enforce")
        with pytest.raises(GateRejected) as refused:
            await _submit(db, owner, "fresh-retry", source=original)
        assert refused.value.reason == GateReason.ROLLOUT_PAUSED and refused.value.status == 503
        _publish(lab, owner.context.tenant_id, "off")
        legacy = await _submit(db, owner, "fresh-retry", source=original)
        assert legacy.input_id is not None
        row = await db.get(ConversationRunInput, legacy.input_id)
        assert row and row.admission_inspection_status == "not_required"
        assert _TEXT in str(row.input_payload)


@pytest.mark.parametrize(("before", "after"), [("off", "enforce"), ("enforce", "off")])
async def test_receipt_bound_plaintext_retry_across_company_publication(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    before: GateMode,
    after: GateMode,
) -> None:
    _publish(lab, owner.context.tenant_id, before)
    async with tenant_session(owner.context, maker=sessions) as db:
        original = await _original(db, owner)
        original_row = await db.get(ConversationRunInput, original)
        assert original_row is not None and original_row.admission_policy_snapshot is not None
        original_version = original_row.admission_policy_version
        _publish(lab, owner.context.tenant_id, after)
        with monkeypatch.context() as pause:
            pause.setattr(settings, "conversation_gate_web_enabled", False)
            with pytest.raises(GateRejected) as paused:
                await _submit(db, owner, "governed-retry", source=original)
            assert (paused.value.reason, paused.value.status) == (GateReason.ROLLOUT_PAUSED, 503)
        scanned = []

        def check_before_lock(text: str, packs: Sequence[str]) -> list[Finding]:
            assert not db.in_transaction()
            scanned.append(text)
            return detect(text, packs)

        monkeypatch.setattr(ingress, "detect", check_before_lock)
        binding = await _submit(db, owner, "governed-retry", source=original)
        assert binding.input_id is not None and binding.input_id != original
        masked_text = "Write to [이메일]"
        assert (masked_text if before == "enforce" else _TEXT) in scanned
        saved = await db.get(ConversationRunInput, binding.input_id)
        assert (
            saved is not None
            and saved.status == "pending"
            and saved.admission_inspection_status == "complete"
        )
        assert (saved.admission_policy_version == original_version) is (before == "enforce")
        assert saved.input_payload["messages"] == [
            {"id": str(saved.id), "role": "user", "content": masked_text}
        ]
        digest_version = await db.scalar(
            sa.select(AgUiCommandReceipt.request_digest_version).where(
                AgUiCommandReceipt.input_id == saved.id
            )
        )
        assert digest_version and digest_version.startswith("tenant-hmac-v1:")
        claimed = await claim_next_input(
            db, context=owner.context, conversation_id=owner.conversation
        )
        assert claimed is not None and claimed.input.id == saved.id
        run_policy = admission_policy_for_run(claimed.run.metadata_json, owner.context.tenant_id)
        assert run_policy and run_policy.version == saved.admission_policy_version
        assert run_policy.mode == "enforce" and run_policy.prohibit_original
        await db.commit()
        attempts_before_replay = len(scanned)
        recovered = await _submit(db, owner, "governed-retry", source=original)
        assert recovered.input_id == binding.input_id and recovered.run_id == claimed.run.id
        assert len(scanned) == attempts_before_replay


@pytest.mark.parametrize("change_payload", [True, False], ids=["source-hash", "source-revision"])
async def test_changed_source_after_detached_inspection(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    change_payload: bool,
) -> None:
    _publish(lab, owner.context.tenant_id, "observe")
    async with tenant_session(owner.context, maker=sessions) as db:
        original = await _original(db, owner)
        _publish(lab, owner.context.tenant_id, "enforce")

        def update_after_read(text: str, packs: Sequence[str]) -> list[Finding]:
            if text == _TEXT:
                assert not db.in_transaction()
                update = sa.update(ConversationRunInput).where(ConversationRunInput.id == original)
                if change_payload:
                    update = update.values(
                        input_payload={
                            "messages": [
                                {
                                    "id": str(original),
                                    "role": "user",
                                    "content": "Edited ordinary text",
                                }
                            ]
                        }
                    )
                else:
                    update = update.values(revision=ConversationRunInput.revision + 1)
                with lab.admin.begin() as editor:
                    editor.execute(update)
            return detect(text, packs)

        monkeypatch.setattr(ingress, "detect", update_after_read)
        with pytest.raises((AppError, HTTPException)) as stale:
            await _submit(db, owner, "retry-after-edit", source=original)
        assert _status(stale.value) == 409
        for table in (AgUiCommandReceipt, ConversationRunInput):
            assert (
                await db.scalar(
                    sa.select(sa.func.count())
                    .select_from(table)
                    .where(table.conversation_id == owner.conversation)
                )
                == 1
            )


@pytest.mark.parametrize("same_wire", [True, False])
async def test_competing_retry_recovers_the_receipt_after_the_latest_run_advances(
    lab: RlsLab,
    owner: Actor,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    same_wire: bool,
) -> None:
    _publish(lab, owner.context.tenant_id, "observe")
    async with tenant_session(owner.context, maker=sessions) as first:
        original = await _original(first, owner)
    _publish(lab, owner.context.tenant_id, "enforce")
    async with (
        tenant_session(owner.context, maker=sessions) as winner,
        tenant_session(owner.context, maker=sessions) as waiting,
    ):
        absent, claimed = asyncio.Event(), asyncio.Event()
        lookup = ag_ui_web_gate.has_command_receipt

        async def wait_after_absence(
            db: AsyncSession, context: OrgContext, conversation_id: UUID, public_run_id: str
        ) -> bool:
            exists = await lookup(db, context, conversation_id, public_run_id)
            if db is waiting and not absent.is_set():
                assert not exists
                absent.set()
                await claimed.wait()
            return exists

        monkeypatch.setattr(ag_ui_web_gate, "has_command_receipt", wait_after_absence)

        async def concurrent_request() -> AgUiRunBinding | AppError:
            try:
                return await _submit(
                    waiting, owner, "same-retry", source=original if same_wire else uuid4()
                )
            except AppError as exc:
                return exc

        async with asyncio.timeout(20), asyncio.TaskGroup() as requests:
            second = requests.create_task(concurrent_request())
            await absent.wait()
            accepted = await _submit(winner, owner, "same-retry", source=original)
            run = await claim_next_input(
                winner, context=owner.context, conversation_id=owner.conversation
            )
            assert run is not None and run.input.id == accepted.input_id
            await winner.commit()
            claimed.set()

        result = second.result()
        if same_wire:
            assert isinstance(result, AgUiRunBinding) and result.input_id == accepted.input_id
        else:
            assert isinstance(result, AppError) and (result.status, result.code) == (
                409,
                "AG_UI_RUN_ID_CONFLICT",
            )
        bound_inputs = await winner.scalars(
            sa.select(AgUiCommandReceipt.input_id).where(
                AgUiCommandReceipt.conversation_id == owner.conversation,
                AgUiCommandReceipt.public_run_id == "same-retry",
            )
        )
        assert bound_inputs.all() == [accepted.input_id]
        assert (
            await winner.scalar(
                sa.select(sa.func.count())
                .select_from(ConversationRunInput)
                .where(ConversationRunInput.conversation_id == owner.conversation)
            )
            == 2
        )
