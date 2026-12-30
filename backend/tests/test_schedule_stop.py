"""A schedule that stops itself when the condition its owner wrote is met.

Only the model and the approval tool's transport are stand-ins.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import BaseMessage, SystemMessage
from sqlalchemy import delete

from app.agent_runtime import schedule_stop, trigger_executor
from app.approvals import inbox, service
from app.authz.org_context import OrgContext
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.tool import AgentToolLink
from tests.conftest import TestSession
from tests.test_asked_calls import APPROVE, ask
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_ingress_every_entrance import CONTACT, _policy
from tests.test_run_commands import worker_site as worker_site
from tests.tool_gateway.test_preapproval_resume import local_worker as local_worker
from tests.tool_gateway.test_schedule_approvals import REJECT, Schedule, StepModel, purge
from tests.tool_gateway.test_schedule_approvals import schedule as schedule

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions", "local_worker")

CONDITION = "지난 티켓이 모두 지워지면"
REASON = "지난 티켓 3건을 모두 지웠습니다."


def stop(call_id: str = "stop") -> dict[str, Any]:
    return ask(schedule_stop.NAME, {"reason": REASON}, call_id)


@pytest.fixture(autouse=True)
def session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schedule_stop, "async_session", TestSession)


class Watching(StepModel):
    prompts: list[str] = []
    tools: list[list[str]] = []

    def bind_tools(self, tools: Any, **_: Any) -> Any:
        self.tools.append([str(getattr(t, "name", None) or t.get("name")) for t in tools])
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.prompts.append("\n".join(m.text for m in messages if isinstance(m, SystemMessage)))
        return super()._generate(messages, *args, **kwargs)


async def condition(schedule: Schedule, text: str | None = CONDITION) -> None:
    schedule.trigger.stop_condition = text
    await schedule.db.commit()


async def stored(schedule: Schedule) -> AgentTrigger:
    async with TestSession() as db:
        return await db.get_one(AgentTrigger, schedule.trigger.id)


@pytest.mark.parametrize("path", ["lease", "ordinary"])
async def test_the_schedule_pauses_after_the_run_that_met_its_condition(
    schedule: Schedule, path: str
) -> None:
    """An agent with a tool that needs approval never takes the lease."""
    await condition(schedule)
    schedule.model.steps = [stop()]
    if path == "lease":
        await schedule.db.execute(delete(AgentToolLink))
        await schedule.db.commit()
    ended = await schedule.fire("inbox")
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, ended.conversation_run_id)
    assert run.llm_path == (path if path == "lease" else None)
    trigger = await stored(schedule)
    assert (ended.status, ended.stop_condition, ended.stop_reason) == ("success", CONDITION, REASON)
    assert (trigger.status, trigger.stop_reason, trigger.next_run_at) == ("paused", REASON, None)


async def test_the_agent_hears_the_condition_only_when_there_is_one(
    schedule: Schedule, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Watching(steps=[], slow_stream_delay_seconds=0)
    for name in ("runtime_component_builder", "executor"):
        monkeypatch.setattr(
            f"app.agent_runtime.{name}._build_model_candidates", lambda _cfg: [model]
        )
    ended = await schedule.fire("inbox")
    assert ended.status == "success" and CONDITION not in model.prompts[-1]
    assert not any(schedule_stop.NAME in names for names in model.tools)
    await condition(schedule)
    async with TestSession() as db:
        row = await db.get_one(AgentTriggerRun, ended.id)
        await db.delete(row)
        await db.commit()
    ended = await schedule.fire("inbox")
    assert ended.status == "success" and CONDITION in model.prompts[-1]
    assert schedule_stop.NAME in model.tools[-1]
    assert (await stored(schedule)).status == "active"


@pytest.mark.parametrize("order", ["before", "after"])
async def test_an_approval_in_the_same_run_holds_the_stop_until_the_run_ends(
    schedule: Schedule, order: str
) -> None:
    await condition(schedule)
    steps = [stop(), purge()] if order == "before" else [purge(), stop()]
    schedule.model.steps = steps
    assert (await schedule.fire("inbox")).status == "waiting"
    assert (await stored(schedule)).status == "active"
    ended = await schedule.decide(APPROVE)
    assert (ended.status, ended.stop_reason) == ("success", REASON)
    assert (await stored(schedule)).status == "paused"


async def test_a_run_whose_approval_expired_stops_nothing(schedule: Schedule) -> None:
    await condition(schedule)
    schedule.model.steps = [stop(), purge()]
    assert (await schedule.fire("inbox")).status == "waiting"
    [card] = await schedule.waiting()
    async with TestSession() as db:
        row = await db.get_one(ApprovalRequest, card.id)
        row.expires_at = service.now() - timedelta(minutes=1)
        await db.commit()
    assert await inbox.expire_due() == 1
    ended = await schedule.continued()
    assert (ended.status, ended.stop_reason) == ("failed", REASON)
    trigger = await stored(schedule)
    assert (trigger.status, trigger.stop_reason) == ("active", None)


async def test_a_refused_call_does_not_undo_the_stop_of_a_run_that_finished(
    schedule: Schedule,
) -> None:
    await condition(schedule)
    schedule.model.steps = [stop(), purge()]
    assert (await schedule.fire("inbox")).status == "waiting"
    ended = await schedule.decide(REJECT)
    assert (ended.status, ended.stop_reason) == ("success", REASON)
    assert (await stored(schedule)).status == "paused"


async def test_a_manual_run_tries_the_condition_without_pausing(schedule: Schedule) -> None:
    await condition(schedule)
    schedule.model.steps = [stop()]
    await schedule.db.commit()
    await trigger_executor.execute_trigger(str(schedule.trigger.id), force=True)
    ended = await schedule.run()
    assert (ended.status, ended.source, ended.stop_reason) == ("success", "run_now", REASON)
    assert (await stored(schedule)).status == "active"


@pytest.mark.parametrize("block", [False, True])
async def test_the_input_check_covers_the_condition(schedule: Schedule, block: bool) -> None:
    await condition(schedule, f"{CONTACT} 주소로 온 티켓이 모두 지워지면")
    await _policy(schedule.db, tenant_id=schedule.agent.tenant_id, block=block)
    schedule.model.steps = [stop()]
    ended = await schedule.fire("blocked")
    trigger = await stored(schedule)
    assert CONTACT in (trigger.stop_condition or "")
    if block:
        assert (ended.reason_code, ended.stop_condition) == ("guardrail_blocked", None)
        assert trigger.status == "active"
    else:
        assert ended.stop_condition and CONTACT not in ended.stop_condition
        assert "티켓이 모두 지워지면" in ended.stop_condition
        assert trigger.status == "paused"


async def test_the_reason_never_keeps_a_secret(schedule: Schedule) -> None:
    await condition(schedule)
    schedule.model.steps = [purge()]
    waiting = await schedule.fire("inbox")
    asked = schedule_stop.stop_of(waiting)
    assert waiting.status == "waiting" and asked
    owner = OrgContext(schedule.agent.org_id, schedule.agent.tenant_id, schedule.agent.user_id)
    token = "ghp_" + "a1B2" * 9
    await schedule_stop.tool(asked, owner).ainvoke({"reason": f"토큰 {token} 확인"})
    ended = await schedule.decide(APPROVE)
    assert ended.stop_reason == (await stored(schedule)).stop_reason == "토큰 [비밀값] 확인"


async def test_a_condition_edited_during_the_run_is_not_applied_by_it(
    schedule: Schedule, monkeypatch: pytest.MonkeyPatch
) -> None:
    await condition(schedule)
    schedule.model.steps = [stop()]
    finish = trigger_executor.trigger_service.finish_trigger_run

    async def edited(db: Any, **kwargs: Any) -> None:
        async with TestSession() as other:
            row = await other.get_one(AgentTrigger, schedule.trigger.id)
            row.stop_condition = "티켓이 100건을 넘으면"
            await other.commit()
        await finish(db, **kwargs)

    monkeypatch.setattr(trigger_executor.trigger_service, "finish_trigger_run", edited)
    ended = await schedule.fire("blocked")
    assert ended.stop_reason == REASON and (await stored(schedule)).status == "active"


async def test_the_owner_sets_resumes_and_clears_it(
    schedule: Schedule, client: AsyncClient
) -> None:
    base = f"/api/agents/{schedule.agent.id}/triggers"
    made = await client.post(
        base,
        json={
            "trigger_type": "interval",
            "schedule_config": {"interval_minutes": 30},
            "input_message": "티켓 정리",
            "stop_condition": "  지난 티켓이\n모두 지워지면 ",
        },
    )
    assert made.status_code == 201, made.text
    assert made.json()["stop_condition"] == "지난 티켓이 모두 지워지면"
    async with TestSession() as db:
        row = await db.get_one(AgentTrigger, uuid.UUID(made.json()["id"]))
        row.status, row.stop_reason = "paused", REASON
        await db.commit()
    for listing in (base, "/api/triggers"):
        [shown] = [
            row for row in (await client.get(listing)).json() if row["id"] == made.json()["id"]
        ]
        assert (shown["stop_condition"], shown["stop_reason"]) == (
            "지난 티켓이 모두 지워지면",
            REASON,
        )
    path = f"{base}/{made.json()['id']}"
    resumed = await client.put(path, json={"status": "active"})
    assert resumed.status_code == 200, resumed.text
    assert (resumed.json()["status"], resumed.json()["stop_reason"]) == ("active", None)
    cleared = await client.put(path, json={"stop_condition": ""})
    assert cleared.json()["stop_condition"] is None
    await client.put(path, json={"stop_condition": "언제나"})
    once_only = {
        "trigger_type": "one_time",
        "schedule_config": {"scheduled_at": "2027-01-10T10:00:00"},
    }
    changed = await client.put(path, json=once_only)
    assert changed.status_code == 200 and changed.json()["stop_condition"] is None
    refused = await client.put(path, json={"stop_condition": "가" * 501})
    assert refused.status_code == 422, refused.text
    once = await client.post(
        base,
        json={
            "trigger_type": "one_time",
            "schedule_config": {"scheduled_at": "2027-01-10T10:00:00"},
            "input_message": "한 번만",
            "stop_condition": "언제나",
        },
    )
    assert once.status_code == 422, once.text
