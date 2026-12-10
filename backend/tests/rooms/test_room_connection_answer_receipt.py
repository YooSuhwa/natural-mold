"""A changed Room connection decision cannot reuse the original command receipt."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_news_connection import bind_run_news, build_room_news_tool
from app.agent_runtime.runtime.connection_guard import ConnectionGuardMiddleware
from app.agent_runtime.runtime.connection_guard_policy import build_connection_guard_policy
from app.approvals.room_native_connection import RoomNativeConnection, from_native_connection
from app.approvals.room_questions import _slot_digest
from app.authz.room_execution_scope import room_context_for_question
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.guardrails.pinning import admission_policy_for_run
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.room_answer_command import RoomAnswer
from app.services.ag_ui_pending_checkpoint import decode_pending_checkpoint
from app.services.room_connection_answer import verify_connection_answer
from app.services.room_journal import claim_command
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.f07_support import run_graph
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_native_connection_scope import _bind, _configuration, _linked_news


async def _expired_connection(
    db: AsyncSession, rows: ExecutionRows
) -> tuple[RoomQuestionWait, RoomNativeConnection]:
    resource = await _linked_news(db, rows)
    credential = await _bind(db, rows, resource)
    cfg = await _configuration(db, rows)
    [config] = cfg.tools_config
    tool = build_room_news_tool(config)
    bind_run_news(rows.run, (resource.id, credential.id))
    credential.status = "expired"
    await db.commit()
    guard = ConnectionGuardMiddleware(build_connection_guard_policy(cfg, [tool], mode="interrupt"))
    message = AIMessage(
        "", tool_calls=[{"name": tool.name, "id": "news-call", "args": {"query": "news"}}]
    )
    run = run_graph([message], [tool], [guard], interrupt_on={tool.name: True})
    run.config["configurable"] = run_configurable(
        str(rows.conversation.id), rows.run.id, rows.actor.tenant_id
    )
    [native] = (await run.start())["__interrupt__"]
    pending = decode_pending_checkpoint(await run.agent.checkpointer.aget_tuple(run.config))
    assert cfg.conversation_gate is not None and pending is not None
    [entry] = pending.interrupts
    source = from_native_connection(
        native.id,
        entry["value"],
        entry["ns"],
        native.value,
        task_id=pending.root_task_ids[native.id],
        policy=cfg.conversation_gate,
    )
    assert source is not None and source.credential_id == credential.id
    rows.run.status, rows.run.is_active, rows.run.interrupt_id = "interrupted", False, native.id
    rows.assignment.status, rows.assignment.wait_reason = "waiting", "connection"
    wait = RoomQuestionWait(
        room_id=rows.room.id,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        target_user_id=rows.actor.user_id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        assignment_id=rows.assignment.id,
        conversation_id=rows.conversation.id,
        run_id=rows.run.id,
        interrupt_id=native.id,
        kind="connection",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(wait)
    await db.flush()
    return wait, source


async def test_signed_skip_cannot_be_replayed_with_another_action_token_or_version(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard_policy.async_session", TestSession
    )
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    wait, source = await _expired_connection(db, rows)
    command = RoomAnswer.model_validate(
        {
            "operation": "room_answer",
            "clientRequestId": str(uuid4()),
            "assignmentId": str(rows.assignment.id),
            "waitId": str(wait.id),
            "answerToken": "a" * 64,
            "answer": {"kind": "connection", "action": "skip", "attempt": source.attempt},
        }
    )
    receipt, replayed = await claim_command(
        db,
        rows.actor,
        room_id=rows.room.id,
        command_id=command.client_request_id,
        operation=command.operation,
        payload=command.model_dump(mode="json", by_alias=True),
        member_period_id=rows.period.id,
    )
    assert not replayed
    context = await room_context_for_question(db, wait.id, actor=rows.actor)
    policy = admission_policy_for_run(rows.run.metadata_json, rows.actor.tenant_id)
    assert policy is not None
    decision = {
        **command.answer.model_dump(),
        "type": "room_answer",
        "receiptId": str(receipt.id),
        "slot": _slot_digest(source),
        "policy": policy.version,
        "semantics": room_policy_semantic_digest(policy),
        "detector": policy.detector_version,
        "token": command.answer_token,
    }
    response = await verify_connection_answer(
        db, wait, source, receipt, rows.period.id, decision, context=context
    )
    assert response.interrupt_id == source.interrupt_id
    assert response.response == {
        "decisions": [{"type": "respond", "message": "skip", "attempt": source.attempt}]
    }

    get_parent = AsyncMock(side_effect=AssertionError("Unverified decision read the parent run"))
    monkeypatch.setattr(db, "get_one", get_parent)
    for change in (
        {"action": "retry"},
        {"action": "cancel"},
        {"action": "approve"},
        {"token": "b" * 64},
        {"attempt": True},
        {"attempt": source.attempt + 1},
    ):
        with pytest.raises(GateRejected) as error:
            await verify_connection_answer(
                db,
                wait,
                source,
                receipt,
                rows.period.id,
                {**decision, **change},
                context=context,
            )
        assert error.value.reason == GateReason.INVALID_ADMISSION
    for version, reason in (
        ("sha256-v1", GateReason.INVALID_ADMISSION),
        ("tenant-hmac-v1:unavailable", GateReason.DIGEST_KEY_UNAVAILABLE),
    ):
        with monkeypatch.context() as changed:
            changed.setattr(receipt, "digest_version", version)
            with pytest.raises(GateRejected) as error:
                await verify_connection_answer(
                    db, wait, source, receipt, rows.period.id, decision, context=context
                )
            assert error.value.reason == reason
    get_parent.assert_not_awaited()
