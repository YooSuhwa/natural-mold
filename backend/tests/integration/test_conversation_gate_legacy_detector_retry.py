"""Old Schift policy pins keep their exact origin through detached retry and first write."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import database
from app.conversation_gate import korean_detector
from app.conversation_gate.decisions import GateReason, GateRejected
from app.database import tenant_session
from app.models import ConversationRunInput
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.audit_event import AuditEvent
from app.models.guardrail_model_setting import GuardrailModelSetting
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import Actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.test_conversation_gate_protected_retry import _original, _publish, _submit
from tests.integration.test_conversation_gate_protected_retry import owner as owner
from tests.test_conversation_gate_korean_detector import SIDECAR

_LEGACY_BUNDLE = "ko-pii-1.15.2+schift-v7-9d9bc145/v1"


@pytest.fixture
async def detector_database(
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[None]:
    # Route detached detector configuration reads to this same disposable, non-owner DB.
    monkeypatch.setattr(database, "engine", sessions.kw["bind"])
    monkeypatch.setattr(database, "_guardrail_metadata_engines", {})
    try:
        yield
    finally:
        await database.shutdown_database()


@pytest.mark.usefixtures("detector_database")
@pytest.mark.parametrize("rotate_origin", [False, True], ids=["same-origin", "origin-changed"])
async def test_retry_of_pre_upgrade_schift_turn_checks_its_sealed_origin(
    lab: RlsLab,
    sessions: async_sessionmaker[AsyncSession],
    owner: Actor,
    monkeypatch: pytest.MonkeyPatch,
    rotate_origin: bool,
) -> None:
    with lab.admin.begin() as operator:
        operator.execute(
            insert(GuardrailModelSetting)
            .values(id=1, enabled=True, url=SIDECAR)
            .on_conflict_do_update(index_elements=["id"], set_={"enabled": True, "url": SIDECAR})
        )
    _publish(lab, owner.context.tenant_id, "enforce", detector="kr_model")
    scanned: list[str] = []
    retrying = False
    async with tenant_session(owner.context, maker=sessions) as db:

        def schift_response(request: httpx.Request) -> httpx.Response:
            assert not db.in_transaction() and str(request.url).startswith(SIDECAR + "/")
            if request.method == "GET":
                assert request.url.path == "/healthz"
                return httpx.Response(200, json={"model": korean_detector.MODEL_ID})
            assert request.url.path == "/detect"
            [text] = json.loads(request.content)["texts"]
            scanned.append(text)
            if retrying and rotate_origin and text == "Write to [이메일]":
                with lab.admin.begin() as operator:
                    operator.execute(
                        sa.update(GuardrailModelSetting)
                        .where(GuardrailModelSetting.id == 1)
                        .values(url="http://127.0.0.1:8096")
                    )
            return httpx.Response(200, json={"model": korean_detector.MODEL_ID, "results": [[]]})

        client = korean_detector.outbound_http_client

        def mock_wire(**kwargs: Any) -> httpx.AsyncClient:
            return client(**kwargs, transport=httpx.MockTransport(schift_response))

        monkeypatch.setattr(korean_detector, "outbound_http_client", mock_wire)

        # Create the original queue, receipt and failed physical run under the actual v1 wire pin.
        version = korean_detector._version
        with monkeypatch.context() as pre_upgrade:

            def old_version(enabled: bool, url: str, *, bundle: str = _LEGACY_BUNDLE) -> str:
                return version(enabled, url, bundle=bundle)

            pre_upgrade.setattr(korean_detector, "_version", old_version)
            original = await _original(db, owner)
        row = await db.get(ConversationRunInput, original)
        legacy_pin = version(True, SIDECAR, bundle=_LEGACY_BUNDLE)
        assert row is not None and row.admission_detector_version == legacy_pin
        legacy_version = row.admission_policy_version
        current_pin = await korean_detector.pinned_detector_version(db)
        assert current_pin == legacy_pin.replace("/v1:", "/v2:")
        await db.rollback()

        _publish(lab, owner.context.tenant_id, "off")
        scanned.clear()
        retrying = True
        retry_receipts = sa.select(AgUiCommandReceipt).where(
            AgUiCommandReceipt.conversation_id == owner.conversation,
            AgUiCommandReceipt.public_run_id == "legacy-detector",
        )
        if rotate_origin:
            with pytest.raises(GateRejected) as refused:
                await _submit(db, owner, "legacy-detector", source=original)
            assert (refused.value.reason, refused.value.status) == (GateReason.STALE_POLICY, 503)
            assert (await db.scalars(retry_receipts)).all() == []
            refusal = (
                await db.scalars(
                    sa.select(AuditEvent.event_metadata).where(
                        AuditEvent.action == "conversation_gate.decision",
                        AuditEvent.target_id == str(owner.conversation),
                        AuditEvent.reason_code == GateReason.STALE_POLICY.value,
                    )
                )
            ).one()
            assert refusal == {"policy_version": legacy_version}
            assert (
                await db.scalars(
                    sa.select(ConversationRunInput.id).where(
                        ConversationRunInput.conversation_id == owner.conversation
                    )
                )
            ).all() == [original]
        else:
            replay = await _submit(db, owner, "legacy-detector", source=original)
            assert replay.input_id is not None and replay.input_id != original
            queued = await db.get(ConversationRunInput, replay.input_id)
            assert (
                queued is not None
                and queued.status == "pending"
                and queued.admission_policy_version == legacy_version
            )
            receipt = (await db.scalars(retry_receipts)).one()
            assert receipt.input_id == queued.id and receipt.request_digest_version.startswith(
                "tenant-hmac-v1:"
            )
        assert "Write to [이메일]" in scanned
