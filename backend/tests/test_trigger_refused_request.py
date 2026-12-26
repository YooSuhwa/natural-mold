"""A scheduled request a guardrail or the model provider refused stays in its history only."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from langchain_core.messages import HumanMessage
from sqlalchemy import select

from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.guardrails import history
from app.guardrails.conversation_copies import REFUSED_INPUT_PREVIEW
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.models.memory import UserMemorySettings
from app.services.memory_trigger_memo import TRIGGER_MEMO_JOB
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_agent_lifecycle_trigger_runtime import _seed_trigger

pytestmark = pytest.mark.usefixtures("legacy_run_executor")


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
async def test_a_refused_schedule_request_feeds_no_memo_and_no_preview(
    refused: bool, enabled: bool
) -> None:
    trigger_id, _ = await _seed_trigger()
    if enabled:
        async with TestSession() as db:
            db.add(UserMemorySettings(user_id=TEST_USER_ID, trigger_memory_write_policy="auto"))
            await db.commit()

    async def invoke(cfg: Any, messages: list[dict[str, str]], **_kwargs: Any) -> str:
        if refused:
            with patch.object(
                history, "get_config", lambda: {"configurable": {"checkpoint_ns": ""}}
            ):
                history.note_refused_input([HumanMessage(messages[0]["content"], id="req")])
        return "거부 안내" if refused else "done"

    with (
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
        patch("app.agent_runtime.trigger_executor.execute_agent_invoke", invoke),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id), force=True)

    async with TestSession() as db:
        trigger_run = await db.scalar(
            select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger_id)
        )
        assert trigger_run is not None and trigger_run.status == "success"
        run = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.conversation_id == trigger_run.conversation_id
            )
        )
        assert run is not None
        memo_jobs = (await db.scalars(select(Job).where(Job.type == TRIGGER_MEMO_JOB))).all()
    if refused:
        assert run.input_preview == REFUSED_INPUT_PREVIEW
        assert memo_jobs == []
    else:
        assert run.input_preview == "run now"
        assert len(memo_jobs) == int(enabled)


@pytest.mark.asyncio
async def test_a_schedule_cut_at_the_output_limit_records_a_code_the_screen_explains() -> None:
    trigger_id, _ = await _seed_trigger()

    async def invoke(*_args: Any, **_kwargs: Any) -> str:
        raise OutputLimitError

    with (
        patch("app.agent_runtime.trigger_executor.async_session", TestSession),
        patch("app.agent_runtime.trigger_executor.execute_agent_invoke", invoke),
    ):
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id), force=True)

    async with TestSession() as db:
        trigger_run = await db.scalar(
            select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger_id)
        )
        trigger = await db.get(AgentTrigger, trigger_id)
    assert trigger_run is not None and trigger is not None
    assert trigger_run.status == "failed"
    assert (trigger_run.error_message, trigger.last_error) == (
        "output_truncated",
        "output_truncated",
    )
