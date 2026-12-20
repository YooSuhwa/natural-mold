from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.async_tasks import results
from app.conversation_gate.policy import GatePolicy
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation_run_input import ConversationRunInput
from tests.test_async_tasks import (
    ANSWER,
    OWNER,
    Parent,
    _end,
    _start,
)
from tests.test_async_tasks import (
    background_work_on as background_work_on,
)
from tests.test_async_tasks import (
    parent as parent,
)


@pytest.mark.parametrize("state", ["idle", "working", "waiting"])
async def test_results_disappear_from_parent_after_delegation_ends(
    db: AsyncSession, client: AsyncClient, parent: Parent, background_work_on: AsyncMock, state: str
) -> None:
    job = await _start(db, parent)
    cid, child, jid, rid = (
        parent.scope.conversation_id,
        job.child_conversation_id,
        job.id,
        job.child_run_id,
    )
    if state == "idle":
        await _end(db, parent.run_id)
    elif state == "waiting":
        await _end(db, parent.run_id, "interrupted", interrupt_id="pending")
    await _end(db, rid)
    receipt = await results.deliver_result(db, job, OWNER)
    assert receipt
    await db.commit()
    base = f"/api/conversations/{cid}"
    urls = [f"{base}/inbox"]
    if state == "idle":
        assert receipt.input
        uid, revision = receipt.input.id, receipt.input.revision
        urls.extend([f"{base}/run-inputs", f"{base}/run-inputs?input_id={uid}"])
    else:
        assert receipt.steer
        uid, revision = receipt.steer.id, 0
        urls.extend([f"{base}/steers", f"{base}/runs/{parent.run_id}/steers"])
    for path in urls:
        response = await client.get(path)
        assert response.status_code == 200 and str(uid) in response.text and ANSWER in response.text
    await db.execute(
        delete(AgentSubAgentLink).where(
            AgentSubAgentLink.sub_agent_id == UUID(parent.target.agent_id)
        )
    )
    await db.commit()
    for path in urls:
        response = await client.get(path)
        assert response.status_code == 200
        assert all(str(value) not in response.text for value in (uid, child, rid, jid, ANSWER))
    if state == "idle":
        response = await client.post(
            f"{base}/run-inputs/{uid}/promote", json={"expected_revision": revision}
        )
        assert response.status_code == 404 and ANSWER not in response.text
        response = await client.post(
            f"{base}/run-inputs/reorder",
            json={"ordered_input_ids": [str(uid)], "expected_revisions": {str(uid): revision}},
        )
        assert response.status_code == 409 and ANSWER not in response.text
        response = await client.delete(
            f"{base}/run-inputs/{uid}", params={"expected_revision": revision}
        )
        assert response.status_code == 404 and ANSWER not in response.text
        stored = await db.get_one(ConversationRunInput, uid, populate_existing=True)
        assert (stored.status, stored.revision) == ("pending", revision)


@pytest.mark.parametrize("phase", ["queued", "claimed", "waiting", "staged"])
async def test_result_cannot_reach_model_when_delegation_ends(
    db: AsyncSession, parent: Parent, background_work_on: AsyncMock, phase: str
) -> None:
    from app.agent_runtime.model_input_receipt import text_digest
    from app.conversation_gate.decisions import GateRejected
    from app.services.conversation_run_queue_claim import claim_next_input
    from app.services.conversation_run_steers import claim_steers_for_model, verify_staged_steers

    job = await _start(db, parent)
    cid = parent.scope.conversation_id
    if phase in ("queued", "claimed"):
        await _end(db, parent.run_id)
    await _end(db, job.child_run_id)
    receipt = await results.deliver_result(db, job, OWNER)
    assert receipt
    await db.commit()
    staged: dict[UUID, tuple[str, str | None]] = {}
    if phase == "claimed":
        assert await claim_next_input(db, conversation_id=cid, context=OWNER)
        await db.commit()
    if phase == "staged":
        [row] = await claim_steers_for_model(db, conversation_id=cid, run_id=parent.run_id)
        digest = text_digest(row.text)
        staged = {row.id: (digest, digest)}
        await db.commit()
        await verify_staged_steers(db, conversation_id=cid, run_id=parent.run_id, staged=staged)
    await db.execute(
        delete(AgentSubAgentLink).where(
            AgentSubAgentLink.sub_agent_id == UUID(parent.target.agent_id)
        )
    )
    await db.commit()
    if phase == "queued":
        assert not await claim_next_input(db, conversation_id=cid, context=OWNER)
        assert receipt.input and receipt.input.status == "canceled"
    elif phase == "claimed":
        from app.guardrails.pinning import queue_admission_policy

        assert receipt.input
        with pytest.raises(GateRejected):
            await queue_admission_policy(db, receipt.input, OWNER, conversation_source="ui")
    elif phase == "waiting":
        assert not await claim_steers_for_model(db, conversation_id=cid, run_id=parent.run_id)
    else:
        with pytest.raises(GateRejected):
            await verify_staged_steers(db, conversation_id=cid, run_id=parent.run_id, staged=staged)


async def test_hidden_result_leaves_the_users_instruction_available(
    db: AsyncSession, parent: Parent, background_work_on: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uuid import uuid4

    from app.config import settings
    from app.services.conversation_run_steers import admit_steer, claim_steers_for_model

    monkeypatch.setattr(settings, "conversation_gate_web_default_enabled", False)
    job = await _start(db, parent)
    await _end(db, job.child_run_id)
    receipt = await results.deliver_result(db, job, OWNER)
    assert receipt and receipt.steer
    await db.commit()
    cid = parent.scope.conversation_id
    own = await admit_steer(
        db,
        conversation_id=cid,
        run_id=parent.run_id,
        context=OWNER,
        client_request_id=uuid4(),
        text="내가 보낸 지시",
    )
    await db.execute(
        delete(AgentSubAgentLink).where(
            AgentSubAgentLink.sub_agent_id == UUID(parent.target.agent_id)
        )
    )
    await db.commit()
    claimed = await claim_steers_for_model(db, conversation_id=cid, run_id=parent.run_id)
    assert [r.id for r in claimed] == [own.id]
    assert receipt.steer.delivery_started_at is None


@pytest.mark.parametrize("path", ["inbox", "run-inputs"])
async def test_result_access_is_rechecked_after_output_inspection(
    db: AsyncSession,
    client: AsyncClient,
    parent: Parent,
    background_work_on: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    from app.schemas.conversation_gate import ConversationGateConfig
    from app.services import conversation_gate_queue_display as display
    from tests.sqlite_test_engine import TestSession
    from tests.test_conversation_gate_web_input_shapes import _publish_policy

    job = await _start(db, parent)
    await _end(db, parent.run_id)
    await _end(db, job.child_run_id)
    receipt = await results.deliver_result(db, job, OWNER)
    assert receipt and receipt.input
    uid = receipt.input.id
    await db.commit()
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    inspect = display._visible_text
    revoked = False

    async def inspect_and_revoke(
        policy: GatePolicy, text: str, *, identifier: bool = False
    ) -> str | None:
        nonlocal revoked
        safe = await inspect(policy, text, identifier=identifier)
        if ANSWER in text and not revoked:
            async with TestSession() as writer:
                await writer.execute(
                    delete(AgentSubAgentLink).where(
                        AgentSubAgentLink.sub_agent_id == UUID(parent.target.agent_id)
                    )
                )
                await writer.commit()
            revoked = True
        return safe

    monkeypatch.setattr(display, "_visible_text", inspect_and_revoke)
    response = await client.get(f"/api/conversations/{parent.scope.conversation_id}/{path}")
    assert revoked and response.status_code == 200
    assert str(uid) not in response.text and ANSWER not in response.text


@pytest.mark.parametrize(
    "candidate",
    [
        UUID("82e5f813-c579-409d-b322-edef0a98dd7c"),
        UUID("deadcafe-abcd-4bad-8fac-a01012345678"),
    ],
)
async def test_result_receipt_remains_readable_after_protection_is_enabled(
    db: AsyncSession,
    parent: Parent,
    background_work_on: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    candidate: UUID,
) -> None:
    from types import SimpleNamespace
    from uuid import uuid5

    from app.conversation_gate import runtime_ids
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.history_ids import checked_history_input_id
    from app.conversation_runs import inbox

    job = await _start(db, parent)
    await _end(db, parent.run_id)
    await _end(db, job.child_run_id)
    safe = UUID("decadefa-baad-4bed-8ead-afeedabcdefa")
    ids = iter((candidate, safe))
    monkeypatch.setattr(inbox, "uuid", SimpleNamespace(uuid4=lambda: next(ids), uuid5=uuid5))
    monkeypatch.setattr(runtime_ids, "uuid4", lambda: next(ids))
    receipt = await results.deliver_result(db, job, OWNER)
    assert receipt and receipt.input
    await db.commit()

    policy = GatePolicy(OWNER.tenant_id, "enforce", surface="web_chat")
    with pytest.raises(GateRejected):
        await checked_history_input_id(policy, str(candidate), direction="egress")
    row = await db.get_one(ConversationRunInput, receipt.input.id, populate_existing=True)
    for direction in ("ingress", "egress"):
        assert await checked_history_input_id(policy, str(row.id), direction=direction) == str(safe)
    assert row.id == safe
    messages = row.input_payload["messages"]
    assert isinstance(messages, list) and len(messages) == 1
    message = messages[0]
    assert isinstance(message, dict) and message["id"] == str(safe)
    assert str(candidate) not in str(row.input_payload)
    assert await results.deliver_result(db, job, OWNER) is None


async def test_result_steer_checks_the_derived_message_id_before_delivery(
    db: AsyncSession,
    parent: Parent,
    background_work_on: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import event

    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.conversation_gate import runtime_ids
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.history_ids import checked_history_input_id
    from app.models.conversation_run_steer import ConversationRunSteer

    job = await _start(db, parent)
    await _end(db, job.child_run_id)
    ambiguous, safe = UUID(int=22, version=4), UUID(int=23, version=4)
    ids = iter((ambiguous, safe))
    monkeypatch.setattr(runtime_ids, "uuid4", lambda: next(ids))

    def default_id(mapper: object, connection: object, row: ConversationRunSteer) -> None:
        if row.id is None:
            row.id = ambiguous

    event.listen(ConversationRunSteer, "before_insert", default_id)
    try:
        receipt = await results.deliver_result(db, job, OWNER)
    finally:
        event.remove(ConversationRunSteer, "before_insert", default_id)
    assert receipt and receipt.steer
    await db.commit()
    policy = GatePolicy(OWNER.tenant_id, "enforce", surface="web_chat")
    with pytest.raises(GateRejected):
        await checked_history_input_id(policy, steer_message_id(ambiguous), direction="ingress")
    mid = steer_message_id(receipt.steer.id)
    assert await checked_history_input_id(policy, mid, direction="ingress") == steer_message_id(
        safe
    )
    assert await results.deliver_result(db, job, OWNER) is None


@pytest.mark.parametrize("idle", [True, False])
async def test_receipt_id_exhaustion_keeps_the_result_available_for_retry(
    db: AsyncSession,
    parent: Parent,
    background_work_on: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    idle: bool,
) -> None:
    from app.conversation_gate import runtime_ids
    from app.exceptions import AppError
    from app.models.independent_chat_job import IndependentChatJob

    job = await _start(db, parent)
    if idle:
        await _end(db, parent.run_id)
    await _end(db, job.child_run_id)
    job_id = job.id
    with monkeypatch.context() as collision:
        collision.setattr(runtime_ids, "unambiguous_uuid", lambda _: False)
        with pytest.raises(AppError) as failure:
            await results.deliver_result(db, job, OWNER)
        assert failure.value.status == 503
    await db.rollback()
    pending = await db.get_one(IndependentChatJob, job_id)
    assert pending.result_owed and pending.result_delivered_run_id is None
    receipt = await results.deliver_result(db, pending, OWNER)
    assert receipt and receipt.created
    assert (receipt.input is not None) == idle
    await db.commit()
    assert await results.deliver_result(db, pending, OWNER) is None
