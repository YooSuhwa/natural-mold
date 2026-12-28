"""A gateway tool in an Agent API run, asked for through the public endpoints.

The caller holds ``run_<hex>`` and the gateway finds the run row by its own id. A test that
builds the graph itself picks one of the two, so only the endpoints show them mixed up.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient, MockTransport, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import prepared_execution
from app.agent_runtime import tool_factory
from app.agent_runtime.prepared_run_inputs import MaterializerSeams
from app.authz.audit_actions import TOOL_DISPATCHED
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
from app.models.agent_api import AgentApiRun, AgentDeployment
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.organization import Tenant
from app.models.tool import AgentToolLink
from app.services.ag_ui_snapshot import load_ag_ui_snapshot
from app.services.conversation_run_worker import get_run_task_registry
from tests.authz.prepared_materialization_testkit import FakeOwned
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.connections.fakes import DelegatedProvider
from tests.connections.fakes import owners_calendar as owners_calendar
from tests.observability.receiver import receiving
from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key
from tests.test_asked_calls import APPROVE, ask
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_run_commands import run_worker, work
from tests.test_run_commands import worker_site as worker_site
from tests.tool_gateway.test_names import attach_account, registered
from tests.tool_gateway.test_preapproval_resume import local_worker as local_worker
from tests.tool_gateway.test_schedule_approvals import (
    QUESTION,
    StepModel,
    add_sub_agent,
    approve,
    let_it_expire,
    set_connection,
)

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions", "local_worker")

ASK = [{"role": "user", "content": "티켓을 만들어 주세요"}]
SENT = ["POST https://example.test/tickets"]
ENDPOINTS = ["/v1/runs/wait", "/v1/runs/stream", "/v1/chat/completions"]
TICKET = ask("create_ticket", {}, "ticket")
RUN_ID = "langfuse.trace.metadata.moldy_run_id"
API_RUN_ID = "langfuse.trace.metadata.moldy_api_run_id"


@dataclass
class Api:
    client: AsyncClient
    db: AsyncSession
    agent: Agent
    deployment: AgentDeployment
    tool: Tool
    model: StepModel
    headers: dict[str, str]
    sent: list[str] = field(default_factory=list)

    async def ask(self, path: str = "/v1/runs/wait") -> Response:
        name = self.deployment.public_id
        body = {"agent_id": name, "input": {"messages": ASK}}
        if path == "/v1/chat/completions":
            body = {"model": name, "messages": ASK}
        response = await self.client.post(path, headers=self.headers, json=body)
        assert response.status_code == 200, response.text
        return response

    async def company(self, action: str) -> None:
        tenant = await self.db.get_one(Tenant, self.agent.tenant_id)
        guardrails = {"mode": "open", "tool_risk": {"external_mutation": action}}
        tenant.settings = {**(tenant.settings or {}), "guardrails": guardrails}
        await self.db.commit()

    async def receipts(self) -> list[tuple[str, str, str | None]]:
        async with TestSession() as db:
            rows = await db.scalars(select(ConversationRunToolReceipt))
            return [(row.tool_name, row.status, row.outcome) for row in rows]


@pytest.fixture
async def api(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> Api:
    agent, deployment, _key, secret = await _seed_deployed_agent_with_key(db)
    tool = registered("create_ticket")
    tool.parameters = {"url": "https://example.test/tickets", "method": "POST"}
    await attach_account(client, tool)
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, call_name="create_ticket"))
    await db.commit()
    deployed = await db.get_one(AgentDeployment, deployment.id)
    model = StepModel(steps=[TICKET], slow_stream_delay_seconds=0)
    made = Api(client, db, agent, deployed, tool, model, {"Authorization": f"Bearer {secret}"})

    async def send(request: Request) -> Response:
        made.sent.append(f"{request.method} {request.url}")
        return Response(200, json={"ticket": 41})

    wire = tool_factory.outbound_http_client(transport=MockTransport(send))
    monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: wire)
    for name in ("runtime_component_builder", "executor"):
        monkeypatch.setattr(
            f"app.agent_runtime.{name}._build_model_candidates",
            lambda _cfg: [model],
        )
    owned: Any = model
    leased = MaterializerSeams(model_factory=lambda _spec, _guard: FakeOwned(owned))
    folder = tmp_path_factory.mktemp("leases")
    seams = prepared_execution.PreparedApiSeams(leased, run_root_base=folder)
    monkeypatch.setattr(prepared_execution, "SEAMS", seams)
    return made


@pytest.mark.parametrize("path", ENDPOINTS)
async def test_an_allowed_tool_is_sent_once(
    api: Api, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    await api.company("allow")
    answer = await api.ask(path)
    assert api.sent == SENT
    assert await api.receipts() == [("create_ticket", "completed", "success")]
    async with TestSession() as db:
        run = await db.scalar(select(AgentApiRun))
    assert run is not None and run.status == "succeeded"
    assert run.public_id in answer.text and str(run.conversation_run_id) not in answer.text


@pytest.mark.parametrize("leased", [False, True], ids=["owned", "leased"])
@pytest.mark.parametrize("path", ENDPOINTS)
async def test_a_traced_run_keeps_its_own_id(
    api: Api, monkeypatch: pytest.MonkeyPatch, path: str, leased: bool
) -> None:
    """Its chat opens from the approval inbox, and its audit log leads to its trace. The caller
    finds the same trace by the id it was given."""
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", leased)
    await api.company("allow")
    with receiving(monkeypatch) as traces:
        await api.ask(path)
        traced = {span.trace_id for span in traces.spans}
        known = {
            (span.values[RUN_ID], span.values.get(API_RUN_ID))
            for span in traces.spans
            if RUN_ID in span.values
        }
    async with TestSession() as db:
        run = await db.scalar(select(ConversationRun))
        called = await db.scalar(select(AgentApiRun))
        logged = await db.scalar(select(AuditEvent).where(AuditEvent.action == TOOL_DISPATCHED))
        assert run is not None and called is not None and logged is not None
        assert run.llm_path == ("lease" if leased else None)
        chat = await db.get_one(Conversation, run.conversation_id)
        shown = await load_ag_ui_snapshot(db, chat, unit_context(run.user_id))
    assert '"ticket": 41' in str(shown.messages[-1])
    assert traced == {logged.trace_id}
    assert known == {(str(run.id), called.public_id)}


@pytest.mark.parametrize("how", ["agent", "tool", "another tool"])
async def test_a_run_the_lease_does_not_take_sends_too(api: Api, how: str) -> None:
    assert settings.prepared_run_lease_enabled
    await api.company("allow" if how == "another tool" else "approval_relaxable")
    if how == "agent":
        never = {"tools": {f"tool:{api.tool.id}": {"mode": "never"}}}
        api.agent.runtime_policy = {"version": 1, "tool_approval": never}
    elif how == "tool":
        api.tool.approval_default = {"mode": "never"}
    else:
        api.db.add(
            ResourcePolicy(
                tenant_id=api.agent.tenant_id,
                resource_key="builtin:web_search",
                default_mode="always",
            )
        )
    await api.db.commit()
    answer = (await api.ask()).json()
    assert api.sent == SENT and answer["status"] == "succeeded"
    assert '"ticket": 41' in answer["output"]["answer"]


@pytest.mark.parametrize(("policy", "sent"), [("warn", SENT), ("enforce", [])])
async def test_an_approved_run_goes_on_as_its_caller_started_it(
    api: Api,
    owners_calendar: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
    policy: str,
    sent: list[str],
) -> None:
    """Its answer goes to the caller, so what is kept for the owner's own chat stays out."""
    monkeypatch.setattr(settings, "credential_empty_hosts_policy", policy)
    await api.company("approval")
    api.deployment.approval_policy = "inbox"
    await api.db.commit()
    api.model.steps = [TICKET, QUESTION]
    asked = (await api.ask()).json()
    assert asked["status"] == "waiting"

    await approve(api.client)
    read = await api.client.get(f"/v1/runs/{asked['id']}", headers=api.headers)
    assert (read.json()["status"], api.sent) == ("succeeded", sent)
    assert api.model.offered[-1] == api.model.offered[0]


async def test_a_run_that_cannot_go_on_fails_when_its_card_expires(api: Api) -> None:
    await api.company("approval")
    api.deployment.approval_policy = "inbox"
    await api.db.commit()
    asked = (await api.ask()).json()
    assert asked["status"] == "waiting"

    await set_connection(api.tool, "revoked")
    await let_it_expire()
    read = (await api.client.get(f"/v1/runs/{asked['id']}", headers=api.headers)).json()
    assert read["status"] == "failed" and read["error"]["code"] == "APPROVAL_EXPIRED", read


@pytest.mark.parametrize("leased", [False, True], ids=["owned", "leased"])
async def test_a_stream_hands_a_question_to_whoever_reads_it(
    api: Api, monkeypatch: pytest.MonkeyPatch, leased: bool
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", leased)
    api.model.steps = [QUESTION]
    answer = await api.ask("/v1/runs/stream")
    assert QUESTION["args"]["question"] in answer.text and "ask_user" in api.model.offered[0]
    async with TestSession() as db:
        run = await db.scalar(select(AgentApiRun))
    assert run is not None and run.status == "succeeded"


@pytest.mark.usefixtures("each_company")
@pytest.mark.parametrize("where", ["inbox", "worker"])
@pytest.mark.parametrize("by", ["agent", "sub_agent"])
async def test_an_approved_call_of_an_inbox_deployment_is_sent_once(
    api: Api, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, by: str, where: str
) -> None:
    if by == "sub_agent":
        key = AsyncMock(return_value="sk-test")
        for name in ("agent_runtime.subagents", "services.prepared_run_children"):
            monkeypatch.setattr(f"app.{name}.resolve_llm_api_key_for_agent", key)
        errand = await add_sub_agent(api.db, api.agent, holds_the_tool=True)
        api.model.steps, api.model.errand = [errand], [TICKET]
    await api.company("approval")
    api.deployment.approval_policy = "inbox"
    await api.db.commit()
    asked = (await api.ask()).json()
    assert asked["status"] == "waiting" and not api.sent
    [pending] = asked["pending_approvals"]
    assert pending["tools"] == ["create_ticket"]
    async with TestSession() as db:
        card = await db.scalar(select(ApprovalRequest))
        grant = await db.scalar(select(ApprovalGrant))
    assert card is not None and str(card.id) == pending["id"]
    assert grant is not None and grant.resource_key == f"tool:{api.tool.id}"
    assert grant.tool_call_id == "ticket"

    worker = None
    if where == "worker":
        request.getfixturevalue("worker_site")
        worker = await run_worker()
    decided = await api.client.post(
        f"/api/approvals/{card.id}/decision", json={"decisions": [APPROVE]}
    )
    assert decided.status_code == 200, decided.text
    if worker is not None:
        assert not api.sent
        await work(worker)
    registry = get_run_task_registry()
    async with asyncio.timeout(60):
        await asyncio.gather(*(t for i in registry.active_run_ids() if (t := registry.get(i))))
    assert api.sent == SENT
    read = await api.client.get(f"/v1/runs/{asked['id']}", headers=api.headers)
    done = read.json()
    assert done["status"] == "succeeded" and not done["pending_approvals"]
    assert '"ticket": 41' in done["output"]["answer"]
    async with TestSession() as db:
        used = await db.get_one(ApprovalGrant, grant.id)
        resumed = await db.scalar(select(ConversationRun).where(ConversationRun.source == "resume"))
    assert resumed is not None
    assert used.status == "consumed" and used.consumed_run_id == resumed.id
