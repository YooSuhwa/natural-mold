"""A schedule and a tier 3 tool, from the firing to the answer in the approval inbox.

Only the model and the tool's transport are stand-ins. The firing, its approval request, the
decision and the run that goes on after it are the product's.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient, Request, Response
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import prepared_run_inputs, tool_factory, trigger_executor
from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.agent_runtime.identity import make_agent_runtime_name
from app.agent_runtime.prepared_run_inputs import MaterializerSeams
from app.approvals import inbox, service
from app.config import settings
from app.models import (
    ApprovalGrant,
    ApprovalRequest,
    ConversationRun,
    ConversationRunToolReceipt,
    ResourcePolicy,
    Tool,
)
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.tool import AgentToolLink
from app.models.user import User
from app.services import prepared_trigger_entry
from app.services.conversation_run_worker import get_run_task_registry
from app.tools.domain import ToolRunContext
from app.tools.registry import registry
from app.tools.tiers import current_tier
from tests.authz.g03_support import ag_ui_resume_input
from tests.authz.prepared_materialization_testkit import FakeOwned
from tests.conftest import TEST_USER_ID, TestSession
from tests.login_fixture import fixture_access
from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key
from tests.test_asked_calls import APPROVE, ask, says
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_run_commands import run_worker, work
from tests.test_run_commands import worker_site as worker_site
from tests.tool_gateway.test_names import attach_account, registered
from tests.tool_gateway.test_preapproval_resume import local_worker as local_worker

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions", "local_worker")

ADDRESS = "https://example.test/tickets"
SENT = f"DELETE {ADDRESS}"
REJECT = {"type": "reject", "message": "지우지 마세요."}
ERRAND = "오래된 티켓을 지워 주세요."


def purge(call_id: str = "one") -> dict[str, Any]:
    return ask("purge", {}, call_id)


class StepModel(E2EScriptedChatModel):
    """Takes its steps one after another, then answers with what came back. A sub-agent takes
    the ``errand`` steps."""

    steps: list[dict[str, Any]]
    errand: list[dict[str, Any]] = []

    def _generate(self, messages: list[BaseMessage], *_: Any, **__: Any) -> ChatResult:
        told = {m.tool_call_id: m.text for m in messages if isinstance(m, ToolMessage)}
        sent_out = any(m.text == ERRAND for m in messages if isinstance(m, HumanMessage))
        steps = self.errand if sent_out else self.steps
        left = [step for step in steps if step["id"] not in told]
        answer = says(left[0]) if left else AIMessage("\n".join(told.values()) or "done")
        return ChatResult(generations=[ChatGeneration(message=answer)])


async def add_sub_agent(db: AsyncSession, agent: Agent, *, holds_the_tool: bool) -> dict[str, Any]:
    """The step that hands it the errand."""
    helper_id = uuid4()
    name = make_agent_runtime_name(helper_id)
    helper = Agent(
        id=helper_id,
        user_id=agent.user_id,
        org_id=agent.org_id,
        tenant_id=agent.tenant_id,
        model_id=agent.model_id,
        name="정리 담당",
        description="오래된 티켓을 정리합니다.",
        system_prompt="맡은 티켓을 정리하세요.",
        runtime_name=name,
    )
    db.add(helper)
    await db.flush()
    db.add(AgentSubAgentLink(parent_agent_id=agent.id, sub_agent_id=helper_id, position=0))
    if holds_the_tool:
        await db.execute(update(AgentToolLink).values(agent_id=helper_id))
    await db.commit()
    return ask("task", {"description": ERRAND, "subagent_type": name}, "errand")


@dataclass
class Schedule:
    client: AsyncClient
    db: AsyncSession
    agent: Agent
    tool: Tool
    trigger: AgentTrigger
    model: StepModel
    sent: list[str] = field(default_factory=list)
    after: Callable[[], Awaitable[None]] | None = None

    async def fire(self, policy: str) -> AgentTriggerRun:
        self.trigger.approval_policy = policy
        await self.db.commit()
        await trigger_executor.execute_trigger(str(self.trigger.id))
        return await self.run()

    async def run(self) -> AgentTriggerRun:
        async with TestSession() as db:
            [row] = list(await db.scalars(select(AgentTriggerRun)))
            return row

    async def waiting(self) -> list[ApprovalRequest]:
        async with TestSession() as db:
            rows = select(ApprovalRequest).where(ApprovalRequest.status == "pending")
            return list(await db.scalars(rows))

    async def decide(self, decision: dict[str, Any]) -> AgentTriggerRun:
        [card] = await self.waiting()
        assert card.source == "trigger" and card.trigger_id == self.trigger.id
        body = {"decisions": [decision]}
        decided = await self.client.post(f"/api/approvals/{card.id}/decision", json=body)
        assert decided.status_code == 200, decided.text
        return await self.continued()

    async def continued(self) -> AgentTriggerRun:
        registry = get_run_task_registry()
        async with asyncio.timeout(60):
            await asyncio.gather(*(t for i in registry.active_run_ids() if (t := registry.get(i))))
        return await self.run()

    async def answer(
        self, where: str, decision: dict[str, Any], request: pytest.FixtureRequest
    ) -> AgentTriggerRun:
        """In the approval inbox (going on here or in a run worker) or on the chat's card."""
        if where == "inbox":
            return await self.decide(decision)
        if where == "worker":
            request.getfixturevalue("worker_site")
            worker = await run_worker()
            assert (await self.decide(decision)).status == "waiting"
            await work(worker)
            return await self.continued()
        [card] = await self.waiting()
        thread = card.conversation_id
        assert thread is not None
        (await self.db.get_one(User, TEST_USER_ID)).is_super_user = False
        await self.db.commit()
        self.client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
        body = ag_ui_resume_input(thread, {"decisions": [decision]}, card.interrupt_id)
        answered = await self.client.post(f"/api/conversations/{thread}/ag-ui/runs", json=body)
        assert answered.status_code == 200, answered.text
        return await self.continued()

    async def preapprove(self) -> None:
        key = f"tool:{self.tool.id}"
        info = await current_tier(self.db, self.agent.tenant_id, key)
        assert info is not None and info.effective_tier == 3
        self.db.add(
            ResourcePolicy(
                tenant_id=self.agent.tenant_id,
                resource_key=key,
                preapprove_tier3=True,
                preapproved_fingerprint=info.tool_fingerprint,
            )
        )
        await self.db.commit()

    async def withdraw(self) -> None:
        async with TestSession() as db:
            await db.execute(delete(ResourcePolicy))
            await db.commit()


@pytest.fixture
async def schedule(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> Schedule:
    agent, *_ = await _seed_deployed_agent_with_key(db)
    tool = registered("purge")
    tool.parameters = {"url": ADDRESS, "method": "DELETE"}
    await attach_account(client, tool)
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, call_name="purge"))
    trigger = AgentTrigger(
        org_id=agent.org_id,
        tenant_id=agent.tenant_id,
        agent_id=agent.id,
        user_id=agent.user_id,
        trigger_type="interval",
        schedule_config={"interval_minutes": 10},
        input_message="지난 티켓을 정리해 주세요.",
        status="active",
        run_count=0,
    )
    db.add(trigger)
    await db.commit()
    model = StepModel(steps=[purge()], slow_stream_delay_seconds=0)
    made = Schedule(client, db, agent, tool, trigger, model)

    async def send(method: str, url: str, **_: Any) -> Response:
        made.sent.append(f"{method} {url}")
        if made.after is not None:
            await made.after()
        return Response(200, json={"deleted": 1}, request=Request(method, url))

    async def key(*_: Any, **__: Any) -> str:
        return "sk-test"

    owned: Any = model
    leased = MaterializerSeams(model_factory=lambda _spec, _guard: FakeOwned(owned))
    folder = tmp_path_factory.mktemp("leases")
    monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: SimpleNamespace(request=send))
    for name in ("runtime_component_builder", "executor"):
        builder = f"app.agent_runtime.{name}._build_model_candidates"
        monkeypatch.setattr(builder, lambda _cfg: [model])
    monkeypatch.setattr(trigger_executor, "async_session", TestSession)
    monkeypatch.setattr(prepared_run_inputs, "materializer_seams", lambda: leased)
    monkeypatch.setattr(prepared_trigger_entry, "prepared_run_root_base", lambda: folder)
    for name in ("credential_resolution", "subagents"):
        monkeypatch.setattr(f"app.agent_runtime.{name}.resolve_llm_api_key_for_agent", key)
    return made


async def test_each_call_waits_in_the_inbox_and_runs_once_it_is_approved(
    schedule: Schedule,
) -> None:
    schedule.model.steps = [purge("one"), purge("two")]
    fired = await schedule.fire("inbox")
    assert (fired.status, schedule.sent) == ("waiting", [])

    asked_again = await schedule.decide(APPROVE)
    assert (asked_again.status, schedule.sent) == ("waiting", [SENT])

    ended = await schedule.decide(APPROVE)
    assert (ended.status, schedule.sent) == ("success", [SENT, SENT])
    assert not await schedule.waiting()


@pytest.mark.parametrize("answer", ["rejected", "nobody"])
async def test_a_call_without_an_approval_is_never_sent(schedule: Schedule, answer: str) -> None:
    await schedule.fire("inbox")
    if answer == "rejected":
        ended = await schedule.decide(REJECT)
        assert ended.status == "success"
    else:
        [card] = await schedule.waiting()
        limit = timedelta(minutes=settings.approval_ttl_minutes)
        assert timedelta(0) < service.aware(card.expires_at) - service.now() <= limit
        async with TestSession() as db:
            row = await db.get_one(ApprovalRequest, card.id)
            row.expires_at = service.now() - timedelta(minutes=1)
            await db.commit()
        assert await inbox.expire_due() == 1
        ended = await schedule.continued()
        assert (ended.status, ended.reason_code) == ("failed", "approval_expired")
    assert not schedule.sent and not await schedule.waiting()


@pytest.mark.parametrize("answer", [APPROVE, REJECT], ids=["approved", "rejected"])
@pytest.mark.parametrize("where", ["inbox", "worker"])
async def test_a_sub_agents_call_goes_on_after_the_answer(
    schedule: Schedule, request: pytest.FixtureRequest, where: str, answer: dict[str, Any]
) -> None:
    errand = await add_sub_agent(schedule.db, schedule.agent, holds_the_tool=True)
    schedule.model.steps, schedule.model.errand = [errand], [purge()]
    fired = await schedule.fire("inbox")
    assert (fired.status, schedule.sent) == ("waiting", [])

    ended = await schedule.answer(where, answer, request)
    assert (ended.status, schedule.sent) == ("success", [SENT] if answer is APPROVE else [])
    assert not await schedule.waiting()


@pytest.mark.parametrize("where", ["inbox", "worker", "chat"])
async def test_a_sub_agent_can_start_after_the_answer(
    schedule: Schedule, request: pytest.FixtureRequest, where: str
) -> None:
    errand = await add_sub_agent(schedule.db, schedule.agent, holds_the_tool=False)
    schedule.model.steps = [purge(), errand]
    await schedule.fire("inbox")

    ended = await schedule.answer(where, APPROVE, request)
    assert (ended.status, schedule.sent) == ("success", [SENT])


async def test_an_address_changed_while_it_waited_is_asked_about_again(schedule: Schedule) -> None:
    await schedule.fire("inbox")
    async with TestSession() as db:
        tool = await db.get_one(Tool, schedule.tool.id)
        tool.parameters = {"url": f"{ADDRESS}/archive", "method": "DELETE"}
        await db.commit()

    asked_again = await schedule.decide(APPROVE)
    assert (asked_again.status, schedule.sent) == ("waiting", [])
    ended = await schedule.decide(APPROVE)
    assert (ended.status, schedule.sent) == ("success", [f"{SENT}/archive"])


async def test_a_schedule_set_to_skip_goes_on_without_the_call(schedule: Schedule) -> None:
    ended = await schedule.fire("blocked")
    assert (ended.status, schedule.sent) == ("success", [])
    assert '"status": "blocked"' in str(ended.output_preview)
    assert not await schedule.waiting()


@pytest.mark.parametrize("withdrawn", [False, True], ids=["allowed", "withdrawn"])
@pytest.mark.parametrize("policy", ["inbox", "blocked"])
async def test_an_advance_permission_covers_the_calls_made_while_it_stands(
    schedule: Schedule, policy: str, withdrawn: bool
) -> None:
    """The run does not take a lease, which has no way to wait once the permission is gone."""
    assert settings.prepared_run_lease_enabled
    await schedule.preapprove()
    schedule.model.steps = [purge("one"), purge("two")]
    if withdrawn:
        schedule.after = schedule.withdraw
    ended = await schedule.fire(policy)
    assert schedule.sent == ([SENT] if withdrawn else [SENT, SENT])
    waits = withdrawn and policy == "inbox"
    assert ended.status == ("waiting" if waits else "success")
    assert len(await schedule.waiting()) == (1 if waits else 0)
    async with TestSession() as db:
        run = await db.scalar(select(ConversationRun))
    assert run is not None and run.llm_path == "ordinary"


async def use_registered(
    schedule: Schedule, monkeypatch: pytest.MonkeyPatch, key: str, **fixed: str
) -> list[dict[str, Any]]:
    """Put a registered tool in place of the purge and keep what it would send."""
    sent: list[dict[str, Any]] = []

    async def run(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append({name: value for name, value in ctx.parameters.items() if value})
        return {"ok": True}

    tool = replace(registry.require(key), runner=run)
    monkeypatch.setitem(registry._items, tool.key, tool)
    await schedule.db.execute(
        update(Tool).values(definition_key=key, parameters=fixed, credential_id=None)
    )
    await schedule.db.commit()
    return sent


async def plan_meeting(schedule: Schedule, *, masked: bool) -> dict[str, Any]:
    """What the model writes. It never sees the name when the agent hides personal data."""
    if masked:
        template = {"mode": "template", "template_ref": "builtin:kr-default", "rule_overrides": {}}
        url = f"/api/agents/{schedule.agent.id}/guardrails"
        assert (await schedule.client.put(url, json=template)).status_code == 200
        schedule.trigger.input_message = "담당자 김민수 과장과 회의를 잡아 주세요."
    name = "<<PERSON_1>>" if masked else "김민수"
    day = "2026-12-30T{}:00:00+09:00"
    return {
        "title": f"{name} 과장 회의",
        "start_time": day.format(10),
        "end_time": day.format(11),
    }


@pytest.mark.parametrize("masked", [False, True], ids=["plain", "masked"])
async def test_a_call_that_leaves_options_out_needs_one_approval(
    schedule: Schedule, monkeypatch: pytest.MonkeyPatch, masked: bool
) -> None:
    """The calendar fills in the attendees, the description and the place."""
    sent = await use_registered(schedule, monkeypatch, "google_calendar_event")
    args = await plan_meeting(schedule, masked=masked)
    schedule.model.steps = [ask("purge", args, "one")]
    assert (await schedule.fire("inbox")).status == "waiting"
    [card] = await schedule.waiting()
    assert card.actions and card.actions[0]["args"] == args

    ended = await schedule.decide(APPROVE)
    assert (ended.status, sent) == ("success", [args | {"title": "김민수 과장 회의"}])
    async with TestSession() as db:
        [grant] = await db.scalars(select(ApprovalGrant))
        [receipt] = await db.scalars(select(ConversationRunToolReceipt))
    assert (grant.status, receipt.arguments_sha256) == ("consumed", grant.args_digest)


@pytest.mark.parametrize("dropped", ["to", "cc"], ids=["fixed by the owner", "unknown"])
async def test_a_card_with_a_value_that_is_not_sent_is_shown_again(
    schedule: Schedule, monkeypatch: pytest.MonkeyPatch, dropped: str
) -> None:
    """The owner fixed the recipient, and the mail has no copies."""
    team = {"to": "team@example.test"}
    sent = await use_registered(schedule, monkeypatch, "gmail_send", **team)
    mail = {"subject": "주간 보고", "body": "이번 주 진행 상황입니다."}
    schedule.model.steps = [ask("purge", mail | {dropped: "boss@example.test"}, "one")]
    assert (await schedule.fire("inbox")).status == "waiting"
    assert ((await schedule.decide(APPROVE)).status, sent) == ("waiting", [])
    [card] = await schedule.waiting()
    assert card.actions and card.actions[0]["args"] == mail

    assert ((await schedule.decide(APPROVE)).status, sent) == ("success", [mail | team])


@pytest.mark.parametrize("dropped", ["location", "room"], ids=["fixed by the owner", "unknown"])
@pytest.mark.parametrize("masked", [False, True], ids=["plain", "masked"])
async def test_a_card_shown_again_keeps_the_name_masked_and_sends_once(
    schedule: Schedule, monkeypatch: pytest.MonkeyPatch, masked: bool, dropped: str
) -> None:
    place = {"location": "본사 3층"}
    sent = await use_registered(schedule, monkeypatch, "google_calendar_event", **place)
    args = await plan_meeting(schedule, masked=masked)
    schedule.model.steps = [ask("purge", args | {dropped: "카페"}, "one")]
    assert (await schedule.fire("inbox")).status == "waiting"
    assert ((await schedule.decide(APPROVE)).status, sent) == ("waiting", [])
    [card] = await schedule.waiting()
    assert card.actions
    shown = {name: value for name, value in card.actions[0]["args"].items() if value}
    assert shown == args

    ended = await schedule.decide(APPROVE)
    assert (ended.status, sent) == ("success", [args | place | {"title": "김민수 과장 회의"}])
