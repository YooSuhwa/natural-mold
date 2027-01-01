"""What an answer handed to a background job or another chat after it read what it may not read."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import select

from app.agent_runtime.runtime_policy import (
    ReferencePolicyV1,
    RuntimePolicyV1,
    runtime_policy_to_json,
)
from app.config import settings
from app.conversation_runs.inbox import AgentInput, admit_inbox_post
from app.conversation_runs.sources import SUBAGENT_RESULT
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.memory import AgentMemorySettings
from app.services import conversation_run_queue_worker
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_queue_launch import launch_claimed_input_here
from app.services.conversation_run_queue_persistence import InputSender
from app.services.conversation_run_state import transition_run
from tests.anthropic_wire import THINKING, tool_use
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.claude_requests import misfit_thinking
from tests.conftest import TEST_USER_ID, TestSession
from tests.feature_setting_helpers import company_allows_independent_work
from tests.test_team_in_chats import REPORT, TeamChat, _says
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team
from tests.test_team_withdrawn_in_chats import _ask, _starts_alike, _switch, _told, prepared

RESULT = f"맡은 일: {REPORT}에 따르면 부산이 1위"


async def _may_give_work_away(team: TeamChat, monkeypatch: pytest.MonkeyPatch) -> None:
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(conversation_run_queue_worker, "async_session", TestSession)
    async with TestSession() as db:
        helper = (await db.scalars(select(Agent).where(Agent.name == "자료 조사"))).one()
        alone = RuntimePolicyV1(version=1, reference=ReferencePolicyV1(past_conversations=False))
        helper.runtime_policy = runtime_policy_to_json(alone)
        db.add(AgentMemorySettings(agent_id=helper.id, memory_policy_override="off"))
        agent = await db.get_one(Agent, team.chat.agent_id)
        works = {"async_subagents": {"agents": {str(helper.id): {}}}}
        agent.runtime_policy = {**(agent.runtime_policy or {"version": 1}), **works}
        await db.commit()


async def _finishes(team: TeamChat, job_id: UUID) -> None:
    """The background job answers with what it was told."""
    async with TestSession() as db:
        job = await db.get_one(IndependentChatJob, job_id)
        run = await db.get_one(ConversationRun, job.child_run_id)
        await transition_run(db, run, "running", worker_instance_id="job")
        saved = empty_checkpoint()
        said = [HumanMessage("분석해 줘", id="job-q"), AIMessage(RESULT, id="job-a")]
        saved["channel_values"] = {"messages": said}
        saved["channel_versions"] = {"messages": 1}
        source: Any = {"moldy_run_id": str(run.id), "moldy_tenant_id": str(TEST_TENANT_ID)}
        thread = {"thread_id": str(job.child_conversation_id), "checkpoint_ns": ""}
        await team.chat.saver.aput({"configurable": thread}, saved, source, {"messages": 1})
        await transition_run(db, run, "completed")
        await db.commit()


async def _is_told(team: TeamChat, job_id: UUID) -> None:
    ctx = unit_context(TEST_USER_ID)
    async with TestSession() as db:
        job = await db.get_one(IndependentChatJob, job_id)
        result = AgentInput(
            conversation_id=team.chat.id,
            context=ctx,
            source=SUBAGENT_RESULT,
            text=RESULT,
            delivery_key=f"{job.id}:{job.child_run_id}:success",
            sender=InputSender(job.child_conversation_id, job.child_run_id, job.id),
        )
        await admit_inbox_post(db, result)
        await db.commit()
        claimed = await claim_next_input(db, conversation_id=team.chat.id, context=ctx)
        assert claimed
        ids = claimed.input.id, claimed.run.id
        await db.commit()
    team.chat.wire.script = [_says("결과를 정리했습니다.")]
    await launch_claimed_input_here(ids[0], expected_run_id=ids[1])


@prepared
@pytest.mark.parametrize("off", [True, False])
@pytest.mark.parametrize("looks", [True, False])
async def test_the_result_of_work_that_was_given_away_after_a_report_is_not_told(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, off: bool, looks: bool
) -> None:
    chat = team.chat
    await _may_give_work_away(team, monkeypatch)
    work = {"description": f"{REPORT}를 이어서 분석해", "subagent_type": team.helper}
    team.told([THINKING, tool_use("start_async_task", work, "toolu_give")], _says("맡겼습니다."))
    assert (await chat.ask("시장 조사")).status == "completed"
    async with TestSession() as db:
        (job_id,) = await db.scalars(select(IndependentChatJob.id))
    base = f"/api/conversations/{chat.id}"
    if off:
        await _switch(False)
    await _ask(chat, "하나")
    first = len(team.asked)
    await _finishes(team, job_id)
    if looks:
        check = tool_use("check_async_task", {"task_id": str(job_id)}, "toolu_check")
        chat.wire.script = [[THINKING, check], _says("둘 답")]
        assert (await chat.ask("둘")).status == "completed"
        assert len(team.asked) == first + 2
    else:
        await _is_told(team, job_id)
        if off:
            with pytest.raises(AssertionError, match="authority_revoked"):
                await chat.last_run()
        else:
            assert (await chat.last_run()).status == "completed"
    assert bool(_told(team.asked[first:], RESULT)) != off
    await _ask(chat, "셋")
    assert bool(_told(team.asked[first:], REPORT)) != off
    assert not misfit_thinking(chat.requests)
    if off or looks:
        assert _starts_alike(team.asked[-2:])

    jobs = await chat.client.get(f"{base}/independent-jobs")
    assert (REPORT in jobs.text) != off
    canceled = await chat.client.post(f"{base}/independent-jobs/{job_id}/cancel")
    assert canceled.status_code == 200 and REPORT not in canceled.text, canceled.text
    progress = await chat.client.get(f"{base}/independent-jobs/{job_id}/progress")
    assert progress.status_code == (404 if off else 200), progress.text
    for path in ("ag-ui/snapshot?display=true", "run-inputs", "inbox", "steers", "messages"):
        answer = await chat.client.get(f"{base}/{path}")
        assert answer.status_code == 200, (path, answer.text)
        assert not off or REPORT not in answer.text, path
