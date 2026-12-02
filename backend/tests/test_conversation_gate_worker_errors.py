from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from langsmith import tracing_context
from langsmith.utils import tracing_is_enabled
from sqlalchemy import select

from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.streaming import StreamErrorRecord
from app.authz.conversation_scope import require_conversation_agent_id
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.credentials.creation import CredentialCreation
from app.dependencies import CurrentUser
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.hooks import AuditHook, HookContext, HookRegistry, LoggingHook
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.credential_audit_log import CredentialAuditLog
from app.services import conversation_run_service, conversation_run_worker
from app.services.conversation_run_execution import AgentStreamExecutor
from app.services.conversation_stream_service import StreamCtx
from tests.authz.run_fixture_config import run_fixture_config
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, create_test_credential, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

_PRIVATE = "provider-failure-probe@example.invalid"


async def _queued_run() -> tuple[UUID, UUID, GatePolicy]:
    conversation_id = await seed_conversation_with_agent()
    policy = GatePolicy(TEST_TENANT_ID, "enforce")
    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conversation),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="fixture",
            metadata={ADMISSION_METADATA_KEY: policy.to_snapshot()},
        )
        await db.commit()
        return conversation_id, run.id, policy


async def _run_worker(
    conversation_id: UUID, run_id: UUID, policy: GatePolicy, executor: AgentStreamExecutor
) -> StreamCtx:
    cfg = await run_fixture_config(run_id, TestSession)
    cfg.conversation_gate = policy
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="fixture")
    stream = await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=cfg,
        user=CurrentUser(
            id=TEST_USER_ID, email="a@example.invalid", name="fixture", is_super_user=True
        ),
        input_payload={"messages": [{"role": "user", "content": "fixture"}]},
        moldy_source="chat",
        executor_fn=executor,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task
    return stream


@pytest.mark.asyncio
@pytest.mark.parametrize("outer_error", [True, False], ids=["worker", "stream-sink"])
async def test_protected_worker_failure_has_no_body(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, outer_error: bool
) -> None:
    conversation_id, run_id, policy = await _queued_run()
    monkeypatch.setattr("app.hooks.builtin.audit_hook.async_session", TestSession)
    async with TestSession() as db:
        credential = await create_test_credential(
            db,
            CredentialCreation(definition_key="openai", name="fixture", data={"api_key": "demo"}),
            unit_context(TEST_USER_ID),
        )
        await db.commit()
        credential_id = credential.id

    async def fail_stream(
        cfg: AgentConfig, _input: Any, **kwargs: Any
    ) -> AsyncGenerator[str, None]:
        assert cfg.conversation_gate == policy
        assert tracing_is_enabled() is False
        hooks = HookRegistry()
        hooks.register(LoggingHook())
        hooks.register(AuditHook())
        callback = HookContext(
            request_id=str(uuid4()),
            kind="tool_call",
            user_id=TEST_USER_ID,
            started_at=datetime.now(UTC),
            tenant_id=TEST_TENANT_ID,
            credential_id=credential_id,
        )
        try:
            raise RuntimeError(_PRIVATE)
        except RuntimeError as cause:
            await hooks.run_failure(callback, cause)
            if outer_error:
                raise GateRejected(GateReason.DETECTOR_UNAVAILABLE) from cause
            kwargs["error_sink"].append(StreamErrorRecord(cause, _PRIVATE))
        return
        yield ""  # pragma: no cover — this executor returns through the stream error sink

    with tracing_context(enabled=True):
        stream = await _run_worker(conversation_id, run_id, policy, fail_stream)
        assert tracing_is_enabled() is True

    async with TestSession() as db:
        saved = await db.get(ConversationRun, run_id)
        assert saved is not None and saved.status == "failed"
        assert saved.error_code == (
            GateReason.DETECTOR_UNAVAILABLE.value if outer_error else "stream_error"
        )
        assert saved.error_message and _PRIVATE not in saved.error_message
        audit = (
            await db.scalars(
                select(CredentialAuditLog).where(
                    CredentialAuditLog.credential_id == credential_id,
                    CredentialAuditLog.action == "invoke",
                )
            )
        ).one()
        assert audit.error and _PRIVATE not in audit.error
    if outer_error:
        assert isinstance(stream.broker.error, GateRejected)
        assert stream.broker.error.__cause__ is None and stream.broker.error.__context__ is None
    assert _PRIVATE not in str(stream.trace_sink)
    assert _PRIVATE not in repr(stream.error_sink)
    assert _PRIVATE not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("competing_worker", [False, True], ids=["queued", "already-running"])
async def test_preparation_refusal_only_finalizes_unclaimed_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, competing_worker: bool
) -> None:
    from app.services import conversation_run_execution

    conversation_id, run_id, policy = await _queued_run()

    async def refused_start(**kwargs: Any) -> None:
        if competing_worker:
            async with TestSession() as db:
                claimed = await db.get(ConversationRun, run_id)
                assert claimed is not None
                await conversation_run_service.transition_run(
                    db, claimed, "running", worker_instance_id="another-worker"
                )
                await db.commit()
        raise GateRejected(GateReason.STALE_POLICY) from ValueError(_PRIVATE)

    async def unused(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        raise AssertionError("unadmitted run must not execute")
        yield ""  # pragma: no cover

    monkeypatch.setattr(conversation_run_execution, "prepare_owned_start", refused_start)
    stream = await _run_worker(conversation_id, run_id, policy, unused)
    async with TestSession() as db:
        saved = await db.get(ConversationRun, run_id)
        assert saved is not None
        if competing_worker:
            assert saved.status == "running" and saved.error_code is None
            assert not stream.trace_sink and not stream.broker.published_count
            assert stream.broker.error is None
        else:
            assert saved.status == "failed" and saved.error_code == GateReason.STALE_POLICY.value
            assert stream.broker.published_count
    assert _PRIVATE not in str(stream.trace_sink)
    assert _PRIVATE not in caplog.text
