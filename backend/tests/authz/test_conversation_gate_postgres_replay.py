"""A committed protected send can be recovered with the original wire request under RLS."""

from collections.abc import Sequence
from unittest.mock import AsyncMock, Mock

import pytest
import sqlalchemy as sa
from ag_ui.core import RunAgentInput
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime.identity import make_agent_runtime_name
from app.config import settings
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.database import tenant_session
from app.dependencies import CurrentUser
from app.exceptions import ConflictError
from app.guardrails.detectors import Finding, detect
from app.guardrails.pinning import admission_policy_for_run
from app.models import Agent, Conversation, ConversationRun, ConversationRunInput, Model, Tenant
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import ag_ui_submission, conversation_run_queue_worker
from app.services.ag_ui_commands import AgUiRunBinding
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.conversation_run_queue_claim import claim_next_input
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_lost_commit_ack_replays_original_digest_while_detector_is_down(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    await _exercise_replay(lab, sessions, monkeypatch, explicit=True)


@pytest.mark.usefixtures("automatic_web_protection")
async def test_default_gate_masks_and_replays_under_rls(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    await _exercise_replay(lab, sessions, monkeypatch, explicit=False)


async def _exercise_replay(
    lab: RlsLab,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    *,
    explicit: bool,
) -> None:
    owner = actor(lab, lab.tenant_a if explicit else lab.tenant_b)
    context = owner.context
    user = CurrentUser(id=context.user_id, name="Owner", email="owner@example.invalid")
    config = ConversationGateConfig(web_mode="enforce", prohibit_original=True)
    with lab.admin.begin() as bootstrap:
        bootstrap.execute(
            sa.update(Conversation)
            .where(Conversation.id == owner.conversation)
            .values(source="draft", title="새 대화")
        )
        if explicit:
            bootstrap.execute(
                sa.update(Tenant)
                .where(Tenant.id == context.tenant_id)
                .values(
                    settings={
                        SETTINGS_KEY: config.model_dump(mode="json"),
                        WEB_PUBLISHED_KEY: True,
                    }
                )
            )
        else:
            original = bootstrap.scalar(
                sa.select(Tenant.settings).where(Tenant.id == context.tenant_id)
            )
            assert (
                original is not None
                and SETTINGS_KEY not in original
                and WEB_PUBLISHED_KEY not in original
            )
        agent_id, model_id = bootstrap.execute(
            sa.select(Agent.id, Agent.model_id).where(Agent.user_id == user.id)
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
    wake = AsyncMock()
    monkeypatch.setattr(ag_ui_submission, "wake_queued_start", wake)
    marker = "moldy-fixture@example.invalid"
    public_id = "replay-after-commit"

    def wire(text: str, run_id: str) -> dict[str, object]:
        return {
            "threadId": str(owner.conversation),
            "runId": run_id,
            "messages": [{"id": "question", "role": "user", "content": text}],
        }

    async def submit(
        db: AsyncSession, text: str = marker, run_id: str = public_id
    ) -> AgUiRunBinding:
        conversation = await db.get(Conversation, owner.conversation)
        assert conversation is not None
        body = wire(text, run_id)
        return await ag_ui_submission.submit_ag_ui_run(
            db,
            request=Request({"type": "http", "headers": []}),
            context=context,
            user=user,
            conversation=conversation,
            run_input=RunAgentInput.model_validate(body),
            wire_input=body,
        )

    async with tenant_session(context, maker=sessions) as first:
        commit = first.commit

        def detect_outside_transaction(text: str, packs: Sequence[str]) -> list[Finding]:
            assert not first.in_transaction()
            return detect(text, packs)

        monkeypatch.setattr(ingress, "detect", detect_outside_transaction)

        async def lose_ack() -> None:
            async with tenant_session(context, maker=sessions) as observer:
                for table in (AgUiCommandReceipt, ConversationRunInput):
                    assert await observer.scalar(sa.select(sa.func.count()).select_from(table)) == 0
            await commit()
            raise ConnectionResetError("connection lost after PostgreSQL commit")

        monkeypatch.setattr(first, "commit", lose_ack)
        with pytest.raises(ConnectionResetError):
            await submit(first)

    detector = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(ingress, "detect", detector)
    async with tenant_session(context, maker=sessions) as retry:
        recovered = await submit(retry)
        assert recovered.input_id is not None
        assert recovered.run_id is None
        with pytest.raises(ConflictError) as mismatch:
            await submit(retry, text="different-user@example.invalid")
        assert mismatch.value.code == "AG_UI_RUN_ID_CONFLICT"
        detector.assert_not_called()
        with pytest.raises(GateRejected) as outage:
            await submit(retry, run_id="new-request")
        assert outage.value.reason == GateReason.TIMEOUT
        detector.assert_called_once()
    wake.assert_not_awaited()

    async with tenant_session(context, maker=sessions) as recovery:
        receipt = (await recovery.scalars(sa.select(AgUiCommandReceipt))).one()
        queued = (await recovery.scalars(sa.select(ConversationRunInput))).one()
        assert receipt.input_id == queued.id == recovered.input_id
        assert receipt.request_digest_version.startswith("tenant-hmac-v1:")
        assert receipt.request_digest != ag_ui_request_digest(wire(marker, public_id))
        assert queued.admission_inspection_status == "complete"
        assert marker not in str(queued.input_payload)
        conversation = await recovery.get(Conversation, owner.conversation)
        assert conversation is not None and conversation.title and marker not in conversation.title
        claimed = await claim_next_input(
            recovery, conversation_id=owner.conversation, context=context
        )
        assert claimed is not None and claimed.input.id == queued.id
        pinned = admission_policy_for_run(claimed.run.metadata_json, context.tenant_id)
        assert pinned is not None and pinned.version == queued.admission_policy_version
        await recovery.commit()
        assert (
            await claim_next_input(recovery, conversation_id=owner.conversation, context=context)
            is None
        )
        assert await recovery.scalar(sa.select(sa.func.count()).select_from(ConversationRun)) == 1
