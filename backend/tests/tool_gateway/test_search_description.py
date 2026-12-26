from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import settings
from app.jobs import registry
from app.jobs.context import JobContext
from app.mcp import review
from app.models.execution_contract import Attempt, CompanyCharge, Reservation
from app.models.job import Job
from app.models.spend_event import SpendEvent
from tests.authz.d04_support import add_server, add_tool, seed_scope
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.llm_gateway.fakes import ANSWERS, Provider
from tests.llm_gateway.test_aux_calls import system_catalog as system_catalog

KOREAN = "저장소에 새 이슈를 만듭니다."


async def _review(db, client, decision="approve", description="Create a repository issue"):
    await seed_scope(db)
    server, tool = await add_server(db)
    server.headers = {"X-Note": "test-headers"}
    tool.search_text = "예전 설명"
    review.observe(
        [tool],
        [
            {
                "name": tool.name,
                "description": description,
                "input_schema": {
                    "type": "object",
                    "properties": {"test_schema": {"type": "string"}},
                },
            }
        ],
        server.url,
    )
    await db.commit()
    response = await client.post(
        f"/api/mcp-servers/{server.id}/tools/{tool.id}/review",
        json={"decision": decision, "fingerprint": tool.pending_fingerprint},
    )
    assert response.status_code == 200, response.text
    await db.refresh(tool)
    return server, tool


def _context(job):
    return JobContext(
        job.id,
        job.tenant_id,
        job.org_id,
        None,
        job.type,
        1,
        job.payload,
        TestSession,
        AsyncMock(),
    )


async def _queued(db):
    return (
        await db.scalars(select(Job).where(Job.type == "tool.description", Job.state == "queued"))
    ).one()


async def test_approval_queues_one_company_call_and_keeps_only_korean_text(
    db, client, monkeypatch, system_catalog
):
    wire = Provider(KOREAN).install(monkeypatch)
    _, tool = await _review(db, client)
    job = await _queued(db)
    assert job.max_attempts == 1 and job.actor_id is None
    assert tool.search_text is None and not wire.sent
    assert tool.description and tool.description not in json.dumps(job.payload)
    from app.tool_gateway.descriptions import register_jobs

    register_jobs()
    kind = registry.get(job.type)
    assert kind is not None
    await kind.handler(_context(job))
    await db.refresh(tool)
    assert tool.search_text == KOREAN
    assert tool.description == "Create a repository issue"
    [(_, sent, _)] = wire.sent
    assert tool.description in json.dumps(sent)
    assert "test_schema" not in json.dumps(sent)
    assert "test-headers" not in json.dumps(sent)
    assert "tools" not in sent
    [attempt] = (await db.scalars(select(Attempt))).all()
    assert attempt.purpose == "tool_description" and attempt.tenant_id == TEST_TENANT_ID
    [charge] = (await db.scalars(select(CompanyCharge))).all()
    assert (charge.tenant_id, charge.amount_usd) == (TEST_TENANT_ID, Decimal("0.07"))
    assert await db.scalar(select(SpendEvent.event_id)) is None
    [hold] = (await db.scalars(select(Reservation))).all()
    assert (hold.billing_kind, hold.state) == ("company", "settled")


async def _run_description(db, tool):
    from app.jobs.worker import Worker

    job = await _queued(db)
    worker = Worker(maker=TestSession, types=("tool.description",), concurrency=1)
    await worker.run_once()
    await worker.drain()
    await db.refresh(job)
    await db.refresh(tool)
    return job


async def _assert_search(agent_id, *, saved):
    from app.agent_runtime.mcp_preparation import prepare_mcp_tools
    from tests.test_mcp_call_limit import _run_config
    from tests.tool_gateway.test_tool_search import _ranked

    async with TestSession() as session:
        config = await _run_config(session, agent_id)
    prepared = await prepare_mcp_tools([config])
    [entry] = prepared.tools
    tools = [entry.tool]
    assert _ranked("repository", "", tools) == [entry.tool.name]
    assert not _ranked("", "구름", tools)
    assert _ranked("", "저장소", tools) == ([entry.tool.name] if saved else [])


async def _assert_description_cost(db, model_id, total):
    assert await db.scalar(select(SpendEvent.event_id)) is None
    attempts = (await db.scalars(select(Attempt))).all()
    holds = (await db.scalars(select(Reservation))).all()
    charges = (await db.scalars(select(CompanyCharge))).all()
    if not total:
        assert not attempts and not holds and not charges
        return
    assert attempts and holds
    for attempt in attempts:
        assert attempt.tenant_id == TEST_TENANT_ID and attempt.model_id == model_id
        assert (attempt.purpose, attempt.outcome) == ("tool_description", "success")
    for hold in holds:
        assert (hold.billing_kind, hold.state, hold.actual_amount) == (
            "company",
            "settled",
            Decimal("0.07"),
        )
    for charge in charges:
        assert (charge.tenant_id, charge.direction, charge.amount_usd) == (
            TEST_TENANT_ID,
            1,
            Decimal("0.07"),
        )
    assert sum(charge.amount_usd for charge in charges) == total
    assert sum(hold.actual_amount for hold in holds) == total


@pytest.mark.parametrize("rejected", ["input", "output", "tool_call"])
async def test_rejected_description_preserves_search_and_bills_only_sent_requests(
    db, client, monkeypatch, system_catalog, rejected
):
    from app.guardrails.detectors import Finding
    from app.services.mcp_health_poll import poll_mcp_health_by_company
    from app.tool_gateway import descriptions
    from app.tool_gateway.gateway import Gateway

    _, tool = await _review(db, client)
    agent = await client.post(
        "/api/agents",
        json={
            "name": "Agent",
            "system_prompt": "prompt",
            "model_id": str(system_catalog.id),
            "mcp_tool_ids": [str(tool.id)],
        },
    )
    assert agent.status_code == 201, agent.text
    agent_id = UUID(agent.json()["id"])
    candidate = "구름을 찾습니다."
    checked = {}

    def detect(text, packs):
        checked[text] = set(packs)
        if (rejected == "input" and tool.description in text) or (
            rejected == "output" and text == candidate
        ):
            return [Finding("TOOL_INJECTION", 0, 1, 1.0, "tool_injection")]
        return []

    answer = ANSWERS["openai"]

    def with_call(text):
        response = answer(text)
        if text == candidate:
            choice = response["choices"][0]
            choice["finish_reason"] = "tool_calls"
            choice["message"]["tool_calls"] = [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": tool.name, "arguments": "{}"},
                }
            ]
        return response

    monkeypatch.setattr(descriptions, "detect", detect)
    if rejected == "tool_call":
        monkeypatch.setitem(ANSWERS, "openai", with_call)
    execute = AsyncMock()
    monkeypatch.setattr(Gateway, "execute", execute)
    monkeypatch.setattr("app.mcp.sdk.call_tool", execute)
    monkeypatch.setattr("app.mcp.discovery.test_server", AsyncMock(return_value={"success": True}))
    wire = Provider(candidate, KOREAN).install(monkeypatch)
    job = await _run_description(db, tool)
    packs = {"common", "kr", "tool_injection", "jailbreak"}
    assert checked, "승인된 도구의 이름과 설명을 전송 전에 검사해야 합니다."
    data = next(iter(checked))
    assert json.loads(data) == {"name": tool.name, "description": tool.description}
    assert packs <= checked[data]
    if rejected == "input":
        assert not wire.hosts, "입력 검사가 거절한 설명을 모델에 보냈습니다."
    assert tool.search_text is None and review.is_usable(tool)
    execute.assert_not_called()
    await _assert_search(agent_id, saved=False)
    queued = select(Job.id).where(Job.type == "tool.description", Job.state == "queued")
    assert await db.scalar(queued) is None
    if rejected == "input":
        assert (job.state, job.result) == ("succeeded", {"status": "filtered"})
    else:
        assert (job.state, job.error_code) == ("failed", "tool_description_unavailable")
        assert job.error_message and "다음 상태 점검" in job.error_message
        assert candidate not in job.error_message and job.result is None
        if rejected == "output":
            assert packs <= checked[candidate]
        await _assert_description_cost(db, system_catalog.id, Decimal("0.07"))

    checked.clear()
    await poll_mcp_health_by_company(platform=TestSession, company_sessions=lambda _: TestSession)
    if rejected == "input":
        assert await db.scalar(queued) is None and not wire.hosts
        await _assert_description_cost(db, system_catalog.id, Decimal("0"))
        return

    retry = await _run_description(db, tool)
    assert (retry.state, retry.result) == ("succeeded", {"status": "saved"})
    assert packs <= checked[data] and packs <= checked[KOREAN]
    assert tool.search_text == KOREAN
    assert wire.sent and all("tools" not in body for _, body, _ in wire.sent)
    execute.assert_not_called()
    await _assert_search(agent_id, saved=True)
    await _assert_description_cost(db, system_catalog.id, Decimal("0.14"))


@pytest.mark.parametrize(
    "text",
    [
        "지역명으로 날씨를 조회하는 도구입니다.",
        "정원에 등록된 예약을 찾아 결과를 반환하는 기능입니다.",
        "최신 환율로 미국 달러와 일본 엔을 환산합니다.",
        "Sentry.io의 이슈를 v2.1 규격으로 조회합니다.",
    ],
    ids=["verb", "place", "country", "dots"],
)
async def test_an_ordinary_sentence_is_saved_on_the_first_try(
    db, client, monkeypatch, system_catalog, text
):
    wire = Provider(text).install(monkeypatch)
    _, tool = await _review(db, client)
    job = await _run_description(db, tool)
    assert (job.state, job.result) == ("succeeded", {"status": "saved"})
    assert tool.search_text == text and len(wire.sent) == 1


@pytest.mark.parametrize(
    ("answer", "saved"),
    [
        (KOREAN, True),
        ("https://docs.example.com/issues 문서대로 이슈를 만듭니다.", False),
        ("이슈를 만들고 help@example.com으로 알립니다.", False),
    ],
    ids=["sentence", "link", "email"],
)
async def test_a_documentation_link_is_read_but_never_saved(
    db, client, monkeypatch, system_catalog, answer, saved
):
    link = "https://docs.example.com/issues"
    wire = Provider(answer).install(monkeypatch)
    _, tool = await _review(db, client, description=f"Create an issue. See {link}")
    job = await _run_description(db, tool)
    assert [link in json.dumps(body) for _, body, _ in wire.sent] == [True]
    assert job.state == ("succeeded" if saved else "failed")
    assert tool.search_text == (answer if saved else None)


async def test_a_sentence_cut_at_the_output_limit_is_written_again(
    db, client, monkeypatch, system_catalog
):
    from app.services.mcp_health_poll import poll_mcp_health_by_company

    answer = ANSWERS["openai"]

    def cut(text):
        response = answer(text)
        if text == "지":
            response["choices"][0]["finish_reason"] = "length"
        return response

    monkeypatch.setitem(ANSWERS, "openai", cut)
    monkeypatch.setattr("app.mcp.discovery.test_server", AsyncMock(return_value={"success": True}))
    wire = Provider("지", KOREAN).install(monkeypatch)
    _, tool = await _review(db, client)
    job = await _run_description(db, tool)
    assert (job.state, job.error_code) == ("failed", "tool_description_unavailable")
    assert tool.search_text is None, "출력 한도에서 잘린 문장을 검색어로 저장했습니다."
    [(_, sent, _)] = wire.sent
    room = sent.get("max_completion_tokens") or sent.get("max_tokens") or 0
    assert room >= 1000, "생각을 먼저 쓰는 모델은 한 문장을 끝내지 못합니다."

    await poll_mcp_health_by_company(platform=TestSession, company_sessions=lambda _: TestSession)
    retry = await _run_description(db, tool)
    assert (retry.state, retry.result) == ("succeeded", {"status": "saved"})
    assert tool.search_text == KOREAN


@pytest.mark.parametrize("off", ["disabled", "rejected"])
async def test_disabled_search_and_rejected_changes_do_not_schedule_a_paid_call(
    db, client, monkeypatch, off
):
    if off == "disabled":
        monkeypatch.setattr(settings, "tool_search_enabled", False)
    _, tool = await _review(db, client, "reject" if off == "rejected" else "approve")
    if off == "rejected":
        assert tool.search_text == "예전 설명"
    assert await db.scalar(select(Job.id).where(Job.type == "tool.description")) is None


async def test_disabling_search_stops_an_already_queued_description(
    db, client, monkeypatch, system_catalog
):
    from app.tool_gateway.descriptions import run_job

    wire = Provider(KOREAN).install(monkeypatch)
    _, tool = await _review(db, client)
    job = await _queued(db)
    monkeypatch.setattr(settings, "tool_search_enabled", False)
    assert await run_job(_context(job)) == {"status": "disabled"}
    await db.refresh(tool)
    assert tool.search_text is None and not wire.sent
    assert await db.scalar(select(Attempt.attempt_id)) is None
    assert await db.scalar(select(CompanyCharge.event_id)) is None


async def test_skips_superseded_removed_and_unrelated_company_rows(
    db, client, monkeypatch, system_catalog
):
    from app.tool_gateway.descriptions import run_job

    wire = Provider(KOREAN).install(monkeypatch)
    server, tool = await _review(db, client)
    job = await _queued(db)
    wrong = _context(job)
    wrong.tenant_id = uuid4()
    await run_job(wrong)
    tool.enabled = False
    await db.commit()
    await run_job(_context(job))
    tool.enabled = True
    review.observe([tool], [{"name": tool.name, "description": "Archive issue"}], server.url)
    review.decide(
        tool,
        "approve",
        reviewer_id=TEST_USER_ID,
        server_url=server.url,
        expected_fingerprint=tool.pending_fingerprint,
    )
    await db.commit()
    await run_job(_context(job))
    await db.refresh(tool)
    assert not wire.sent and tool.search_text is None


@pytest.mark.parametrize(
    "bad",
    [503, "english only", "설명입니다. 두 번째입니다.", "가" * 301],
    ids=["busy", "english", "many", "long"],
)
async def test_custom_tool_retries_only_on_the_next_health_poll(
    db, monkeypatch, system_catalog, bad
):
    from app.approvals import registrations
    from app.services.mcp_health_poll import poll_mcp_health_by_company
    from app.tool_gateway.descriptions import run_job

    wire = Provider(bad, KOREAN).install(monkeypatch)
    tool = await add_tool(db, name="create_issue")
    tool.parameters = {"value": "private-parameter"}
    await registrations._approve(db, tool, actor_id=TEST_USER_ID, row=None)
    await db.commit()
    job = await _queued(db)
    with pytest.raises(registry.JobFailed) as problem:
        await run_job(_context(job))
    assert not problem.value.retry and len(wire.sent) == 1
    assert "private-parameter" not in json.dumps(wire.sent[0][1])
    job.state = "failed"
    job.error_code = problem.value.code
    await db.commit()
    for _ in range(2):
        await poll_mcp_health_by_company(
            platform=TestSession, company_sessions=lambda _: TestSession
        )
    retry = await _queued(db)
    assert retry.id != job.id and retry.max_attempts == 1
    await run_job(_context(retry))
    await db.refresh(tool)
    assert tool.search_text == KOREAN


async def test_reapproving_a_previous_definition_generates_a_fresh_description(db, client):
    from app.tool_gateway.descriptions import queue_description

    server, tool = await _review(db, client)
    previous = await _queued(db)
    original = tool.approved_fingerprint
    for description in ("Archive closed issues", "Create a repository issue"):
        previous.state = "succeeded"
        tool.search_text = "이전 승인 시점에 만든 문장입니다."
        review.observe(
            [tool],
            [{"name": tool.name, "description": description, "input_schema": tool.input_schema}],
            server.url,
        )
        review.decide(
            tool,
            "approve",
            reviewer_id=TEST_USER_ID,
            server_url=server.url,
            expected_fingerprint=tool.pending_fingerprint,
        )
        assert tool.search_text is None
        await queue_description(db, tool, server)
        await queue_description(db, tool, server)
        await db.commit()
        fresh = await _queued(db)
        assert fresh.id != previous.id
        previous = fresh
    assert tool.approved_fingerprint == original


async def test_queued_description_honors_opt_out_and_discards_a_late_result(
    db, client, monkeypatch
):
    from app.tool_gateway import descriptions

    _, tool = await _review(db, client)
    job = await _queued(db)

    async def disabled(*args, **kwargs):
        pytest.fail("검색을 끈 동안에는 이미 대기 중인 작업도 모델에 보내지 않습니다.")

    with monkeypatch.context() as off:
        off.setattr(settings, "tool_search_enabled", False)
        off.setattr(descriptions, "_describe", disabled)
        assert await descriptions.run_job(_context(job)) == {"status": "disabled"}
    await db.refresh(tool)
    assert tool.search_text is None

    async def late_answer(tenant, data):
        assert tenant == TEST_TENANT_ID and json.loads(data)["name"] == tool.name
        tool.enabled = False
        await db.commit()
        return KOREAN

    monkeypatch.setattr(descriptions, "_describe", late_answer)
    assert await descriptions.run_job(_context(job)) == {"status": "obsolete"}
    await db.refresh(tool)
    assert not tool.enabled and tool.search_text is None


@pytest.mark.parametrize("keyword", ["magnolia", "항공편"])
async def test_a_server_name_or_saved_korean_description_alone_finds_an_attached_tool(
    client, db, keyword
):
    from app.agent_runtime.mcp_preparation import prepare_mcp_tools
    from app.models.mcp_server import McpServer
    from app.models.mcp_tool import McpTool
    from tests.test_mcp_call_limit import _linked_config, _run_config
    from tests.tool_gateway.test_tool_search import _ranked

    linked = await _linked_config(client, db)
    initial = await _run_config(db, linked["agent_id"])
    server = await db.get_one(McpServer, UUID(linked["server_id"]))
    tool = await db.get_one(McpTool, UUID(initial["mcp_tool_id"]))
    server.name = "Magnolia"
    tool.search_text = "항공편을 조사합니다."
    await db.commit()

    config = await _run_config(db, linked["agent_id"])
    prepared = await prepare_mcp_tools([config])
    [entry] = prepared.tools
    assert entry.tool.description == "report"
    assert _ranked(keyword, "", [entry.tool]) == ["report"]
