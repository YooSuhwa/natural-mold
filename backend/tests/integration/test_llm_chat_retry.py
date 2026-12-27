"""Count actual provider sends and the owner debits that survive a resumed chat."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import openai
import pytest

from app.agent_runtime.recovery_checkpoint_saver import RecoveryCheckpointSaver
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.chat_recovery.fence import RunFence
from app.chat_recovery.model_attempts import RecoveryModelAttemptBlocked
from app.llm_gateway.lifetime import model_lifetime
from tests.agent_runtime.test_direct_stream_retry import _config
from tests.integration.test_chat_recovery_model_attempt_budget import BudgetRun
from tests.integration.test_chat_recovery_model_attempt_budget import run as run
from tests.llm_gateway.fakes import Cut, Provider, frame
from tests.llm_gateway.test_chat_runtime import components, graph, skip_backoff

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def chat_sessions(run: BudgetRun, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.database.async_session", run.sessions)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", run.sessions)


async def _model_step(run: BudgetRun, owner: RunFence) -> Any:
    cfg = replace(
        _config(),
        model_fallback_chain=None,
        thread_id=str(run.target.conversation.conversation_id),
        org_context=run.target.conversation.context,
    )
    runtime = await components(cfg, run_id=run.target.run_id)
    skip_backoff(runtime)
    return graph(runtime, checkpointer=RecoveryCheckpointSaver(run.saver, owner))


async def test_chat_503_cannot_restart_a_spent_step_after_worker_replacement(
    run: BudgetRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Provider(503).install(monkeypatch)
    first = await run.claim()
    async with model_lifetime():
        with pytest.raises(openai.InternalServerError):
            await run.stream(await _model_step(run, first), first, resume=False)
    assert await run.committed_debits() == [3]
    assert wire.hosts == ["gateway.test"] * 3

    replacement = await run.claim()
    async with model_lifetime():
        with pytest.raises(RecoveryModelAttemptBlocked, match="recovery_model_attempt_limit"):
            await run.stream(await _model_step(run, replacement), replacement, resume=True)
    assert wire.hosts == ["gateway.test"] * 3


async def test_chat_does_not_resend_after_the_first_character(
    run: BudgetRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Provider([frame("가"), Cut]).install(monkeypatch)
    owner = await run.claim()
    async with model_lifetime():
        with pytest.raises(PartialModelStreamError):
            await run.stream(await _model_step(run, owner), owner, resume=False)
    assert await run.committed_debits() == [1]
    assert wire.hosts == ["gateway.test"]


async def test_chat_can_recover_if_only_the_opening_frame_was_received(
    run: BudgetRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Provider([frame(), Cut], [frame("완료"), "[DONE]"]).install(monkeypatch)
    owner = await run.claim()
    async with model_lifetime():
        answer = await run.stream(await _model_step(run, owner), owner, resume=False)
    assert answer == "완료"
    assert await run.committed_debits() == [2]
    assert wire.hosts == ["gateway.test", "gateway.test"]
