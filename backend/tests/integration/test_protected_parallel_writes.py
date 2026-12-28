"""A protected web turn waits for two individual writes and submits both in chat."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import prepared_run_inputs
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.prepared_run_inputs import MaterializerSeams
from app.agent_runtime.runtime_config import AgentConfig
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.config import settings
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
from app.dependencies import get_db
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models import (
    Agent,
    ApprovalGrant,
    ApprovalRequest,
    ConversationRun,
    Model,
    Tenant,
)
from app.models import (
    ConversationRunToolReceipt as Receipt,
)
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import conversation_run_worker
from app.services.conversation_run_task_registry import RunTaskRegistry
from tests.authz.f07_support import FakeToolModel
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.prepared_materialization_testkit import ScriptedFactory
from tests.integration.chat_run_support import Chat, open_chat, tool_calls, web_server
from tests.login_fixture import fixture_access, fixture_csrf
from tests.shared_app import SharedApp
from tests.test_conversation_gate_web_input_shapes import _publish_policy

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

WRITES = ("send_note", "save_copy")


@asynccontextmanager
async def _web(chat: Chat) -> AsyncIterator[AsyncClient]:
    async def database() -> AsyncIterator[AsyncSession]:
        async with chat.sessions() as db:
            yield db

    async with chat.sessions() as db:
        tenant = await db.get_one(Tenant, chat.context.tenant_id)
        saved = dict(tenant.settings or {})
        await _publish_policy(
            db, ConversationGateConfig(web_mode="enforce", required_detector="common")
        )

    app = SharedApp()
    app.dependency_overrides[get_db] = database
    csrf = fixture_csrf(chat.user_id)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers={"X-CSRF-Token": csrf},
            cookies={
                settings.cookie_name_access: await fixture_access(
                    chat.user_id, sessions=chat.sessions
                ),
                settings.cookie_name_csrf: csrf,
                ACTIVE_ORG_COOKIE: str(chat.context.org_id),
            },
        ) as client:
            yield client
    finally:
        async with chat.sessions.begin() as db:
            (await db.get_one(Tenant, chat.context.tenant_id)).settings = saved


async def _model_name(chat: Chat, agent_id: UUID) -> str:
    async with chat.sessions() as db:
        agent = await db.get_one(Agent, agent_id)
        return (await db.get_one(Model, agent.model_id)).model_name


async def _writers(chat: Chat, web: str) -> dict[str, list[AIMessage]]:
    scripts: dict[str, list[AIMessage]] = {}
    requests = []
    for tool_name in WRITES:
        await chat.add_child()
        assert chat.owner_id
        await chat.add_http(web, tool_name, method="POST")
        requests.append(("task", {"description": tool_name, "subagent_type": chat.child}))
        scripts[await _model_name(chat, chat.owner_id)] = [
            tool_calls((tool_name, {}), prefix=tool_name),
            AIMessage("확인했습니다."),
        ]
    scripts[await _model_name(chat, chat.agent_id)] = [
        tool_calls(*requests, prefix="delegate"),
        AIMessage("마쳤습니다."),
    ]

    def build(cfg: AgentConfig) -> list[FakeToolModel]:
        return [FakeToolModel(responses=list(scripts[cfg.model_name]))]

    chat.patch.setattr(builder, "_build_model_candidates", build)
    factory = ScriptedFactory(scripts)
    chat.patch.setattr(
        prepared_run_inputs, "materializer_seams", lambda: MaterializerSeams(model_factory=factory)
    )
    return scripts


type Reviews = dict[str, tuple[ApprovalRequest, ApprovalGrant]]


async def _reviews(chat: Chat) -> Reviews:
    query = (
        select(ApprovalRequest, ApprovalGrant)
        .outerjoin(ApprovalGrant, ApprovalGrant.approval_request_id == ApprovalRequest.id)
        .where(ApprovalRequest.conversation_id == chat.conversation_id)
    )
    async with chat.sessions() as db:
        rows = (await db.execute(query)).all()
    assert len(rows) == 2 and len({card.interrupt_id for card, _ in rows}) == 2
    result: Reviews = {}
    for card, grant in rows:
        [action] = card.actions
        name = action["name"]
        assert grant is not None and grant.tool_call_id == f"{name}-1"
        assert grant.resource_key == f"tool:{chat.tools[name]}"
        result[name] = card, grant
    assert set(result) == set(WRITES)
    return result


def _events(text: str) -> list[dict[str, Any]]:
    return [
        json.loads(line.removeprefix("data:"))
        for line in text.splitlines()
        if line.startswith("data:")
    ]


def _children(events: list[dict[str, Any]]) -> set[str]:
    return {event["subagentRunId"] for event in events if event["type"] == "SUBAGENT_STARTED"}


async def _post(
    client: AsyncClient, url: str, command: dict[str, Any], registry: RunTaskRegistry
) -> dict[str, Any]:
    async with asyncio.timeout(90):
        reply = await client.post(url, json=command)
        assert reply.status_code == 200, reply.text[-1500:]
        events = _events(reply.text)
        for run_id in registry.active_run_ids():
            if task := registry.get(run_id):
                await task
        public = command["runId"]
        assert events and events[0]["type"] == "RUN_STARTED" and events[0]["runId"] == public
        if not command.get("resume"):
            root = url.removesuffix("/runs")
            params = {"runId": public}
            snapshot = await client.get(f"{root}/snapshot", params=params)
            assert snapshot.status_code == 200, snapshot.text[-1500:]
            saved = snapshot.json()
            assert (saved["runId"], saved["runStatus"]) == (public, "interrupted")
            if events[-1]["type"] == "RUN_ERROR":
                visible = _children(events)
                [reset] = [event for event in events if event["type"] == "RUN_ERROR"]
                assert reset["code"] == "AG_UI_SNAPSHOT_REQUIRED"
                assert reset["metadata"]["moldy"]["readInterrupted"] is True
                replay = await client.get(f"{root}/stream", params=params)
                assert replay.status_code == 200, replay.text[-1500:]
                events = _events(replay.text)
                assert visible < _children(events)
            assert len(_children(events)) == len(WRITES)
            assert {item["id"] for item in saved["interrupts"]} == {
                item["id"] for item in events[-1]["outcome"]["interrupts"]
            }
        assert [event["type"] for event in events if event["type"].startswith("RUN_")] == [
            "RUN_STARTED",
            "RUN_FINISHED",
        ]
        assert events[0]["runId"] == events[-1]["runId"] == public
        return events[-1]


async def _refuse_inbox(chat: Chat, client: AsyncClient, original: Reviews) -> None:
    listed = await client.get("/api/approvals")
    assert listed.status_code == 200
    assert {row["id"] for row in listed.json()["items"]} == {
        str(card.id) for card, _ in original.values()
    }
    for card, grant in original.values():
        assert card.status == grant.status == "pending"
        response = await client.post(
            f"/api/approvals/{card.id}/decision", json={"decisions": [{"type": "approve"}]}
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "approval_in_chat"
    for name, (card, grant) in (await _reviews(chat)).items():
        first, before = original[name]
        assert (card.id, card.expires_at, grant.id) == (first.id, first.expires_at, before.id)
        assert card.status == grant.status == "pending"
        assert card.decision_no == 0 and card.resumed_run_id is None
        assert grant.consumed_run_id is None


def _assert_run(run: ConversationRun, lease: bool, status: str, policy: GatePolicy) -> None:
    assert (run.status, run.error_code) == (status, None), run.error_message
    assert run.llm_path == ("lease" if lease else "ordinary"), run.llm_fallback_reason
    assert bool(run.runtime_materialization_sha256) is lease
    assert (run.metadata_json or {})[ADMISSION_METADATA_KEY] == policy.to_snapshot()


async def _check_results(chat: Chat, original: Reviews, approved: list[str], resumed: UUID) -> None:
    answered = await _reviews(chat)
    for name, (card, grant) in answered.items():
        first, before = original[name]
        assert (card.id, grant.id) == (first.id, before.id)
        assert (card.channel, card.decision_no, card.resumed_run_id) == ("chat", 1, resumed)
        assert grant.decided_by == chat.user_id
        if name in approved:
            assert (card.status, grant.status, grant.consumed_run_id) == (
                "approved",
                "consumed",
                resumed,
            )
        else:
            assert (card.status, grant.status, grant.consumed_run_id) == (
                "rejected",
                "rejected",
                None,
            )
    async with chat.sessions() as db:
        receipts = await db.scalars(
            select(Receipt).where(
                Receipt.run_id == resumed,
                Receipt.resource_key.in_([g.resource_key for _, g in answered.values()]),
            )
        )
        assert Counter(
            (r.approval_grant_id, r.resource_key, r.effect_kind, r.status, r.outcome)
            for r in receipts
        ) == Counter(
            (grant.id, grant.resource_key, "external_write", "completed", "success")
            for name, (_, grant) in answered.items()
            if name in approved
        )


@pytest.mark.parametrize("lease", [False, True], ids=["ordinary", "lease"])
@pytest.mark.parametrize("second", ["approve", "reject"])
async def test_protected_parallel_writes_resume_together(
    monkeypatch: pytest.MonkeyPatch, lease: bool, second: str
) -> None:
    effects: list[str] = []

    def record_write(path: str) -> tuple[int, bytes]:
        effects.append(path)
        return 200, b"{}"

    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", not lease)
    registry = RunTaskRegistry()
    monkeypatch.setattr(conversation_run_worker, "_registry", registry)
    async with (
        web_server(record_write) as web,
        open_chat(monkeypatch) as chat,
        _web(chat) as client,
    ):
        if lease:
            await chat.use_leases()
        scripts = await _writers(chat, web)
        url = f"/api/conversations/{chat.conversation_id}/ag-ui/runs"
        try:
            finished = await _post(client, url, ag_ui_run_input(chat.conversation_id), registry)
            original = await _reviews(chat)
            assert {item["id"] for item in finished["outcome"]["interrupts"]} == {
                card.interrupt_id for card, _ in original.values()
            }
            parent_id = original[WRITES[0]][0].run_id
            assert all(
                card.run_id == grant.run_id == parent_id for card, grant in original.values()
            )
            following = select(ConversationRun).where(ConversationRun.parent_run_id == parent_id)
            async with chat.sessions() as db:
                policy = await current_web_ingress_policy(db, chat.context.tenant_id)
                assert (policy.mode, policy.surface) == ("enforce", "web_chat")
                parent = await db.get_one(ConversationRun, parent_id)
                _assert_run(parent, lease, "interrupted", policy)
            assert not effects
            await _refuse_inbox(chat, client, original)
            assert not effects
            async with chat.sessions() as db:
                assert await db.scalar(following) is None

            for model in scripts:
                scripts[model] = [AIMessage("마쳤습니다.")]
            decisions = {WRITES[0]: "approve", WRITES[1]: second}
            command = ag_ui_run_input(
                chat.conversation_id,
                messages=[],
                resume=[
                    {
                        "interruptId": original[name][0].interrupt_id,
                        "status": "resolved",
                        "payload": {"decisions": [{"type": decisions[name]}]},
                    }
                    for name in reversed(WRITES)
                ],
            )
            await _post(client, url, command, registry)
            await _post(client, url, command, registry)
        finally:
            await registry.shutdown()
        async with chat.sessions() as db:
            resumed = (await db.scalars(following)).one()
            _assert_run(resumed, lease, "completed", policy)
        approved = [name for name in WRITES if decisions[name] == "approve"]
        assert Counter(effects) == Counter(approved)
        await _check_results(chat, original, approved, resumed.id)
        inbox = await client.get("/api/approvals")
        assert inbox.status_code == 200 and not inbox.json()["items"]
