"""The gateway judges a call by the rules of its run, read with the company policy of now.

The agents are the product's own ``build_agent``; only the tool's transport is a stand-in.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.interrupts import _build_interrupt_on_policy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1
from app.approvals import recording, service
from app.approvals.asked_calls import asked_cards_scope, load_asked_cards
from app.approvals.tool_modes import ToolApprovalPlan, effective
from app.authz.org_context import OrgContext
from app.guardrails.policy import resolve_tool_risk
from app.models import ConversationRun, ResourcePolicy, Tool
from app.models.organization import Tenant
from app.models.skill import Skill
from app.tool_gateway.contracts import ExecutorKind, PreparedCall, ToolCallContext, ToolResult
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from app.tools.keys import ToolRef, attach_parts, attach_tool_ref, skill_ref
from app.tools.risk import (
    ToolRiskLevel,
    attach_tool_risk,
    execute_in_skill_risk,
    risk_metadata_dict,
    unattended_interrupt_policy,
)
from app.tools.tiers import current_tier, tool_tier
from tests.authz.g03_support import seed_conversation
from tests.conftest import TestSession
from tests.test_approval_requests import _interrupted_run, _record
from tests.test_guardrail_tool_risk import ToolRecordingModel
from tests.tool_gateway.test_grant_dispatch import Delivery
from tests.tool_gateway.test_names import registered

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions")

type RunPath = Literal["chat", "trigger", "workflow", "api"]
type Mode = Literal["wait", "block"] | None

RELAXABLE = {"external_mutation": "approval_relaxable"}
OVER_100 = {"all": [{"source": "args", "path": "/count", "op": "gt", "value": 100}]}
DONE = "마쳤습니다."
UNATTENDED: list[tuple[RunPath, Mode]] = [
    ("api", "block"),
    ("trigger", "wait"),
    ("trigger", "block"),
    ("workflow", "wait"),
]
EVERY: list[tuple[RunPath, Mode]] = [("chat", None), *UNATTENDED]


class Http(Delivery):
    kind: ExecutorKind = "http"

    def __init__(self) -> None:
        super().__init__()
        self.after: Callable[[], Awaitable[None]] | None = None

    async def invoke(
        self, ctx: ToolCallContext, call: PreparedCall, account: Any, *, deadline: float
    ) -> ToolResult:
        result = await super().invoke(ctx, call, account, deadline=deadline)
        if self.after:
            await self.after()
        return result


@dataclass(frozen=True, slots=True)
class Ended:
    sent: list[str]
    cards: list[Any]
    messages: list[BaseMessage]

    @property
    def text(self) -> str:
        return str(self.messages[-1].content)

    def answer(self, call_id: str) -> Any:
        [found] = [
            m.content
            for m in self.messages
            if isinstance(m, ToolMessage) and m.tool_call_id == call_id
        ]
        try:
            return json.loads(str(found))
        except json.JSONDecodeError:
            return found


def asks(name: str, call_id: str, **args: Any) -> AIMessage:
    call = {"name": name, "args": args or {"count": 1}, "id": call_id, "type": "tool_call"}
    return AIMessage(content="", tool_calls=[call])


async def company_rule(run: ConversationRun, **actions: str) -> None:
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, run.tenant_id)
        guardrails = {"mode": "open", "tool_risk": actions}
        tenant.settings = {**(tenant.settings or {}), "guardrails": guardrails}
        await db.commit()


@dataclass
class Scene:
    db: AsyncSession
    run: ConversationRun
    row: Tool
    path: RunPath
    mode: Mode
    http: Http = field(default_factory=Http)
    saver: MemorySaver = field(default_factory=MemorySaver)

    @property
    def key(self) -> str:
        return f"tool:{self.row.id}"

    @property
    def context(self) -> OrgContext:
        assert self.run.org_id and self.run.tenant_id
        return OrgContext(self.run.org_id, self.run.tenant_id, self.run.user_id)

    @property
    def tool(self) -> GatewayTool:
        tier = tool_tier(self.row)
        self.http.descriptor = replace(
            self.http.descriptor,
            executor="http",
            call_name=self.row.name,
            resource_key=self.key,
            source_name="http_request",
        )
        run = self.run
        ctx = ToolCallContext(
            tenant_id=str(run.tenant_id), org_id=str(run.org_id), user_id=str(run.user_id)
        )
        made = GatewayTool(self.http.descriptor, Gateway(self.http, timeout_seconds=30), ctx)
        attach_tool_ref(
            made,
            ToolRef(
                self.key,
                self.row.name,
                default=self.row.approval_default,
                effective_tier=tier.effective_tier,
                tool_fingerprint=tier.tool_fingerprint,
            ),
        )
        attach_tool_risk(made, risk_metadata_dict(ToolRiskLevel.EXTERNAL_MUTATION))
        return made

    async def preapprove(self, key: str | None = None) -> None:
        key = key or self.key
        info = await current_tier(self.db, self.context.tenant_id, key)
        assert info is not None and info.effective_tier == 3
        self.db.add(
            ResourcePolicy(
                tenant_id=self.run.tenant_id,
                resource_key=key,
                preapprove_tier3=True,
                preapproved_fingerprint=info.tool_fingerprint,
            )
        )
        await self.db.commit()

    async def withdraw(self) -> None:
        """The administrator takes every advance permission back, on another connection."""
        tenant = self.run.tenant_id
        async with TestSession() as db:
            await db.execute(delete(ResourcePolicy).where(ResourcePolicy.tenant_id == tenant))
            await db.commit()

    async def skills(
        self, folder: Path, monkeypatch: pytest.MonkeyPatch, *slugs: str
    ) -> tuple[Any, list[str], dict[str, str]]:
        """``(execute_in_skill, the commands it ran, each skill's key)`` over saved skills."""
        monkeypatch.setattr("app.tools.tiers.resolve_company_data_path", lambda *_: folder)
        (folder / "run.py").write_text("print(1)")
        run, ran = self.run, []
        rows = [
            Skill(
                user_id=run.user_id,
                org_id=run.org_id,
                tenant_id=run.tenant_id,
                name=slug,
                slug=slug,
                kind="package",
                storage_path=f"skills/{slug}",
            )
            for slug in slugs
        ]
        self.db.add_all(rows)
        await self.db.commit()

        @tool
        async def execute_in_skill(skill_directory: str, command: str) -> str:
            """Run a skill."""
            ran.append(f"{skill_directory}: {command}")
            if self.http.after:
                await self.http.after()
            return "ok"

        attach_tool_risk(execute_in_skill, execute_in_skill_risk())
        refs = {row.slug: skill_ref({"id": str(row.id), "slug": row.slug}) for row in rows}
        attach_parts(execute_in_skill, refs)
        return execute_in_skill, ran, {slug: ref.key for slug, ref in refs.items()}

    def config(self, run: ConversationRun) -> Any:
        return {
            "configurable": {
                "thread_id": str(run.conversation_id),
                "moldy_run_id": str(run.id),
                "moldy_tenant_id": str(run.tenant_id),
            }
        }

    async def agent(
        self,
        *responses: AIMessage,
        tools: list[Any] | None = None,
        settings: Mapping[str, Any] | None = None,
        grants: frozenset[str] = frozenset(),
        subagents: list[dict[str, Any]] | None = None,
        mode: Mode = None,
    ) -> Any:
        tools = [self.tool] if tools is None else tools
        company = await resolve_tool_risk(self.db, self.context.tenant_id, "standard")
        policy = _build_interrupt_on_policy(
            None, tools, include_ask_user=True, is_trigger_mode=False
        )
        return build_agent(
            ToolRecordingModel(responses=[*responses, AIMessage(content=DONE)], offered=[]),
            tools,
            "You are a test agent.",
            checkpointer=self.saver,
            interrupt_on=unattended_interrupt_policy(policy) if mode else policy,
            subagents=subagents,
            tool_risk=company,
            unattended=mode,
            own_files=self.path != "chat",
            tool_approval=ToolApprovalPlan(
                path=self.path,
                settings=ToolApprovalPolicyV1.model_validate(settings or {}),
                company=company,
                grants=grants,
                defaults=bool(self.row.approval_default),
            ),
        )

    async def ended(self, agent: Any, run: ConversationRun) -> Ended:
        state = await agent.aget_state(self.config(run))
        cards = [i.value for task in state.tasks for i in task.interrupts]
        return Ended(self.http.sent, cards, state.values["messages"])

    async def go(self, *responses: AIMessage, **build: Any) -> Ended:
        agent = await self.agent(*responses, mode=self.mode, **build)
        await agent.ainvoke({"messages": [("user", "처리해줘")]}, self.config(self.run))
        return await self.ended(agent, self.run)


async def scene(
    db: AsyncSession,
    path: RunPath,
    mode: Mode,
    *,
    name: str = "create_ticket",
    method: str = "POST",
    default: dict[str, Any] | None = None,
) -> Scene:
    run = await _interrupted_run(db, await seed_conversation(db))
    run.run_source = path.upper()
    run.status, run.is_active = "running", True
    row = registered(name)
    row.parameters = {"url": "https://example.test", "method": method}
    row.approval_default = default
    db.add(row)
    await db.commit()
    await company_rule(run, **RELAXABLE)
    return Scene(db, run, row, path, mode)


def relaxed(how: str, at: Scene) -> dict[str, Any]:
    return {
        "agent": {"settings": {"tools": {at.key: {"mode": "never"}}}},
        "path": {"settings": {"paths": {at.path: "auto"}}},
        "rule": {"settings": {"tools": {at.key: {"mode": "when", "rule": OVER_100}}}},
        "default": {},
        "conversation": {"grants": frozenset({at.key})},
    }[how]


@pytest.mark.parametrize("how", ["agent", "path", "rule", "default"])
@pytest.mark.parametrize(("path", "mode"), EVERY)
async def test_a_call_the_run_may_make_without_asking_is_sent(
    db: AsyncSession, path: RunPath, mode: Mode, how: str
) -> None:
    at = await scene(db, path, mode, default={"mode": "never"} if how == "default" else None)
    ended = await at.go(asks("create_ticket", "c1"), **relaxed(how, at))
    assert ended.sent == ["c1"] and not ended.cards
    assert ended.answer("c1") == "delivered" and ended.text == DONE


async def test_a_tool_allowed_for_the_conversation_is_not_asked_about_again(
    db: AsyncSession,
) -> None:
    at = await scene(db, "chat", None)
    ended = await at.go(asks("create_ticket", "c1"), **relaxed("conversation", at))
    assert ended.sent == ["c1"] and not ended.cards


async def test_the_rule_of_a_tool_reads_the_arguments_of_each_call(db: AsyncSession) -> None:
    at = await scene(db, "chat", None)
    ended = await at.go(
        asks("create_ticket", "few", count=1),
        asks("create_ticket", "many", count=500),
        **relaxed("rule", at),
    )
    assert ended.sent == ["few"]
    [card] = ended.cards
    assert card["action_requests"][0]["args"] == {"count": 500}


@pytest.mark.parametrize(("path", "mode"), EVERY)
async def test_a_company_rule_tightened_during_the_run_holds_for_the_next_call(
    db: AsyncSession, path: RunPath, mode: Mode
) -> None:
    at = await scene(db, path, mode)
    at.http.after = lambda: company_rule(at.run, external_mutation="approval")
    ended = await at.go(
        asks("create_ticket", "c1"), asks("create_ticket", "c2"), **relaxed("agent", at)
    )
    assert ended.sent == ["c1"]
    if mode == "block":
        assert not ended.cards and ended.text == DONE
        assert ended.answer("c2")["status"] == "blocked"
        assert ended.answer("c2")["required_approval"] is True
    else:
        [card] = ended.cards
        assert card["action_requests"][0]["approval_reason"] == "approval_required"


@pytest.mark.parametrize("who", ["agent", "child"])
async def test_what_the_agent_may_skip_does_not_reach_its_child(db: AsyncSession, who: str) -> None:
    """The company let both run until the call; what it then asks for, the child has to ask."""
    at = await scene(db, "chat", None)
    await company_rule(at.run, external_mutation="allow")
    settings = relaxed("agent", at)
    call = asks("create_ticket", "c1")
    child = {
        "name": "writer",
        "description": "Writes tickets.",
        "system_prompt": "Write tickets.",
        "tools": [at.tool],
        "model": ToolRecordingModel(responses=[call, AIMessage(content="ok")], offered=[]),
    }
    first = call if who == "agent" else asks("task", "t1", description="x", subagent_type="writer")
    agent = await at.agent(first, subagents=[child], **settings)
    await company_rule(at.run, **RELAXABLE)
    await agent.ainvoke({"messages": [("user", "처리해줘")]}, at.config(at.run))
    ended = await at.ended(agent, at.run)
    assert ended.sent == (["c1"] if who == "agent" else [])
    assert len(ended.cards) == (0 if who == "agent" else 1)


@pytest.mark.parametrize("how", [None, "agent", "path", "default", "conversation"])
@pytest.mark.parametrize("mode", ["wait", "block"])
async def test_a_schedule_treats_a_tier_3_tool_as_it_is_set_to(
    db: AsyncSession, mode: Mode, how: str | None
) -> None:
    """The call waits for the inbox or is skipped, whatever the agent and its tools allow."""
    default = {"mode": "never"} if how == "default" else None
    at = await scene(db, "trigger", mode, name="purge", method="DELETE", default=default)
    ended = await at.go(asks("purge", "c1"), **(relaxed(how, at) if how else {}))
    assert not ended.sent
    if mode == "wait":
        [card] = ended.cards
        assert card["action_requests"][0]["name"] == "purge"
    else:
        assert not ended.cards and ended.text == DONE
        skipped = ended.answer("c1")
        assert skipped["status"] == "blocked" and skipped["tool"] == "purge"


@pytest.mark.parametrize("mode", ["wait", "block"])
async def test_a_schedule_runs_a_preapproved_tier_3_tool(db: AsyncSession, mode: Mode) -> None:
    at = await scene(db, "trigger", mode, name="purge", method="DELETE")
    await at.preapprove()
    ended = await at.go(asks("purge", "c1"))
    assert ended.sent == ["c1"] and not ended.cards and ended.text == DONE


@pytest.mark.parametrize("mode", ["wait", "block"])
async def test_a_child_agent_of_a_schedule_follows_the_same_setting(
    db: AsyncSession, mode: Mode
) -> None:
    at = await scene(db, "trigger", mode, name="purge", method="DELETE")
    child = {
        "name": "cleaner",
        "description": "Cleans up.",
        "system_prompt": "Clean up.",
        "tools": [at.tool],
        "model": ToolRecordingModel(
            responses=[asks("purge", "c1"), AIMessage(content="못 지웠습니다.")], offered=[]
        ),
    }
    ended = await at.go(
        asks("task", "t1", description="x", subagent_type="cleaner"), tools=[], subagents=[child]
    )
    assert not ended.sent and len(ended.cards) == (1 if mode == "wait" else 0)
    if mode == "block":
        assert ended.answer("t1") == "못 지웠습니다." and ended.text == DONE


def runs_skill(slug: str, call_id: str) -> AIMessage:
    return asks("execute_in_skill", call_id, skill_directory=f"/skills/{slug}", command=call_id)


@pytest.mark.parametrize("mode", ["wait", "block"])
async def test_a_schedule_runs_only_the_skill_that_was_preapproved(
    db: AsyncSession, mode: Mode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = await scene(db, "trigger", mode)
    execute, ran, keys = await at.skills(tmp_path, monkeypatch, "report", "mailer")
    await at.preapprove(keys["report"])
    ended = await at.go(
        *(runs_skill(slug, slug) for slug in ("report", "mailer", "unknown")), tools=[execute]
    )
    assert ran == ["/skills/report: report"] and ended.answer("report") == "ok"
    if mode == "wait":
        [card] = ended.cards
        assert card["action_requests"][0]["args"]["command"] == "mailer"
        return
    assert not ended.cards and ended.text == DONE
    for slug in ("mailer", "unknown"):
        assert ended.answer(slug)["status"] == "blocked"


@pytest.mark.parametrize(("path", "mode"), EVERY)
async def test_a_preapproval_withdrawn_during_the_run_holds_for_the_next_skill_call(
    db: AsyncSession, path: RunPath, mode: Mode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = await scene(db, path, mode)
    execute, ran, keys = await at.skills(tmp_path, monkeypatch, "report")
    await at.preapprove(keys["report"])
    at.http.after = at.withdraw
    ended = await at.go(runs_skill("report", "c1"), runs_skill("report", "c2"), tools=[execute])
    assert ran == ["/skills/report: c1"]
    if mode == "block":
        assert not ended.cards and ended.answer("c2")["status"] == "blocked"
    else:
        [card] = ended.cards
        assert card["action_requests"][0]["args"]["command"] == "c2"


async def test_a_skill_whose_files_changed_during_the_run_asks_before_the_next_call(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = await scene(db, "chat", None)
    execute, ran, keys = await at.skills(tmp_path, monkeypatch, "report")
    await at.preapprove(keys["report"])

    async def replaced() -> None:
        (tmp_path / "run.py").write_text("print(2)")

    at.http.after = replaced
    ended = await at.go(runs_skill("report", "c1"), runs_skill("report", "c2"), tools=[execute])
    assert ran == ["/skills/report: c1"] and len(ended.cards) == 1


async def answered(at: Scene, card: service.PendingInterrupt) -> ConversationRun:
    """The run the product starts once a person approved ``card`` in the inbox."""
    db, run = at.db, at.run
    run.status, run.is_active = "interrupted", False
    await db.commit()
    await _record(db, run, card)
    resumed = ConversationRun(
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        user_id=run.user_id,
        org_id=run.org_id,
        tenant_id=run.tenant_id,
        source="resume",
        run_source="CHAT",
        parent_run_id=run.id,
        status="running",
        owner_generation=1,
        is_active=True,
    )
    db.add(resumed)
    await db.flush()
    await recording.claim_resume(
        db,
        parent_run_id=run.id,
        responses={card.interrupt_id: {"decisions": [{"type": "approve"}]}},
        actor_id=run.user_id,
        resumed_run_id=resumed.id,
    )
    await db.commit()
    return resumed


async def approve(
    at: Scene, stopped: Any, monkeypatch: pytest.MonkeyPatch, *responses: AIMessage, **build: Any
) -> Ended:
    """A person approves the one card ``stopped`` shows, and the run goes on in a new graph."""
    state = await stopped.aget_state(at.config(at.run))
    [asked] = [i for task in state.tasks for i in task.interrupts]
    resumed = await answered(at, service.PendingInterrupt(asked.id, asked.value))
    monkeypatch.setattr(
        "app.approvals.asked_calls.conversation_checkpointer", AsyncMock(return_value=at.saver)
    )
    with asked_cards_scope(await load_asked_cards(at.db, str(at.run.conversation_id), at.context)):
        agent = await at.agent(*responses, **build)
        await agent.ainvoke(
            Command(resume={asked.id: {"decisions": [{"type": "approve"}]}}), at.config(resumed)
        )
    return await at.ended(agent, resumed)


async def test_an_approval_lets_a_schedule_make_only_that_call(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = await scene(db, "trigger", "wait", name="purge", method="DELETE")
    shown = await at.agent(asks("purge", "c1"), mode="wait")
    await shown.ainvoke({"messages": [("user", "정리해줘")]}, at.config(at.run))
    assert not at.http.sent
    ended = await approve(at, shown, monkeypatch, asks("purge", "c2"))
    assert ended.sent == ["c1"] and len(ended.cards) == 1


async def test_an_approval_lets_a_schedule_run_only_that_skill_call(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = await scene(db, "trigger", "wait")
    execute, ran, _ = await at.skills(tmp_path, monkeypatch, "report")
    shown = await at.agent(runs_skill("report", "c1"), tools=[execute], mode="wait")
    await shown.ainvoke({"messages": [("user", "실행해줘")]}, at.config(at.run))
    assert not ran
    ended = await approve(at, shown, monkeypatch, runs_skill("report", "c2"), tools=[execute])
    assert ran == ["/skills/report: c1"] and len(ended.cards) == 1


@pytest.mark.parametrize("allowed_again", [False, True])
async def test_a_skill_call_approved_after_the_preapproval_was_withdrawn_runs_once(
    db: AsyncSession, allowed_again: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = await scene(db, "chat", None)
    execute, ran, keys = await at.skills(tmp_path, monkeypatch, "report")
    await at.preapprove(keys["report"])
    stopped = await at.agent(runs_skill("report", "c1"), tools=[execute])
    await at.withdraw()
    await stopped.ainvoke({"messages": [("user", "실행해줘")]}, at.config(at.run))
    assert not ran
    if allowed_again:
        await at.preapprove(keys["report"])
    ended = await approve(at, stopped, monkeypatch, tools=[execute])
    assert ran == ["/skills/report: c1"] and not ended.cards and ended.text == DONE


@pytest.mark.parametrize(("path", "mode"), [*EVERY, ("trigger", None)])
async def test_a_preapproval_withdrawn_during_the_run_holds_for_the_next_call(
    db: AsyncSession, path: RunPath, mode: Mode
) -> None:
    """The last case is a schedule that went on after an answer in the inbox."""
    at = await scene(db, path, mode, name="purge", method="DELETE")
    if mode is None:
        at.run.run_source = "CHAT"
    await at.preapprove()
    at.http.after = at.withdraw
    ended = await at.go(asks("purge", "c1"), asks("purge", "c2"))
    assert ended.sent == ["c1"]
    if mode == "block":
        assert not ended.cards and ended.answer("c2")["status"] == "blocked"
    else:
        assert len(ended.cards) == 1


async def test_the_settings_table_says_tier_3_asks_on_every_path(db: AsyncSession) -> None:
    at = await scene(db, "trigger", "wait", name="purge", method="DELETE")
    tier = tool_tier(at.row)
    ref = ToolRef(
        at.key, "purge", effective_tier=tier.effective_tier, tool_fingerprint=tier.tool_fingerprint
    )

    async def cells() -> dict[str, str]:
        company = await resolve_tool_risk(db, at.context.tenant_id, "standard")
        found = effective([(ref, ToolRiskLevel.EXTERNAL_MUTATION)], settings=None, company=company)
        return {cell.path: cell.kind for cell in found}

    assert await cells() == dict.fromkeys(("chat", "trigger", "workflow", "api"), "ask")
    await at.preapprove()
    assert set((await cells()).values()) == {"auto"}


async def test_a_blocked_run_that_still_stops_for_an_approval_fails(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.agent_invoke_runner import _invoke_built_agent
    from app.agent_runtime.stream_error_messages import PublicRunError, public_error_text

    at = await scene(db, "api", "block")
    agent = await at.agent(asks("create_ticket", "c1"))
    cfg = AgentConfig(
        provider="openai",
        model_name="m",
        api_key=None,
        base_url=None,
        system_prompt="",
        tools_config=[],
        thread_id=str(at.run.conversation_id),
        org_context=at.context,
        run_path="api",
        unattended_approval="block",
    )
    with pytest.raises(PublicRunError) as failed:
        await _invoke_built_agent(
            cfg,
            agent,
            {"messages": [("user", "처리해줘")]},
            at.config(at.run),
            run_id=str(at.run.id),
            moldy_source="api",
            hooks_enabled=False,
        )
    assert "승인" in str(public_error_text(failed.value)) and not at.http.sent
