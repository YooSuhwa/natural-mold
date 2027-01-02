import json
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.models.agent_trigger import AgentTrigger
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.moldy import MoldyWork
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.moldy_platform import read
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_briefings import account as account
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import HOME
from tests.test_moldy_sessions import configured as configured

TOOL = "moldy_propose_work"


async def begin(db, main, text):
    src = await db.get_one(ConversationRun, UUID(main["typed_args"]["instruction_ref"]))
    start = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=src.conversation_id,
            root_agent_id=src.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview=text,
        ),
    )
    run = await db.get_one(ConversationRun, start.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-route")
    db.add(
        ConversationRunInput(
            conversation_id=run.conversation_id,
            agent_id=run.agent_id,
            run_id=run.id,
            user_id=TEST_USER_ID,
            client_request_id=str(uuid4()),
            source="chat",
            status="claimed",
            position=await db.scalar(
                select(func.max(ConversationRunInput.position)).where(
                    ConversationRunInput.conversation_id == run.conversation_id
                )
            )
            + 1,
            input_payload={"messages": [{"role": "user", "content": text}]},
            attachment_ids=[],
        )
    )
    fence = claim_run_owner(run, "moldy-eg-e-route")
    await db.commit()
    return run, fence


def tools_for(run):
    return {
        t.name: t
        for t in prepared_tool_set(
            [],
            create_tool=lambda _: None,
            allow_mcp=False,
            stored_policy=True,
            main_read=read,
            main_tools=True,
            main_proposals=run.metadata_json.get("moldy_proposals_v1", False),
        ).tools
    }


async def finish(db, run):
    await db.refresh(run)
    await transition_run(db, run, "completed")
    await db.commit()


async def test_first_turn_only_advises_then_self_confirmation_uses_exact_source(
    db, client, main_run, monkeypatch
):
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    run, fence = await begin(db, main_run, "국내 배터리 수요를 심층 조사해 주세요.")
    with run_fence_scope(fence):
        tool = tools_for(run)[TOOL]
        result = json.loads(await tool.ainvoke({"kind": "self"}))
        assert result["status"] == "confirmation_required"
        assert json.loads(await tool.ainvoke({"kind": "self"})) == result
        assert json.loads(await tool.ainvoke({"kind": "monitor"})) == {"unavailable": True}
    assert not (await client.get(HOME)).json().get("proposal")
    await finish(db, run)
    item = (await client.get(HOME)).json()["proposal"]
    assert item["kind"] == "self" and item["source"] == str(run.id)
    assert not await db.scalar(select(MoldyWork))
    assert not await db.scalar(select(AgentTrigger))
    launch.assert_not_awaited()
    body = {
        **main_run,
        "request_id": item["request_id"],
        "typed_args": {"format": "text", "instruction_ref": item["source"]},
    }
    first = await client.post(WORK, json=body)
    assert first.status_code == 201, first.text
    replay = await client.post(WORK, json=body)
    assert replay.status_code == 200 and replay.json() == first.json()
    assert not (await client.get(HOME)).json().get("proposal")
    assert (await db.scalars(select(IndependentChatJob))).one().parent_run_id == run.id
    launch.assert_awaited_once()


@pytest.mark.parametrize(
    ("text", "kind", "calls"),
    [
        ("안녕하세요", "direct", 1),
        ("오늘 서울 날씨는 어때요?", "weather", 2),
        ("국내 공급망을 심층 조사해 주세요.", "self", 2),
        ("한별에게 시장 조사를 맡겨 주세요.", "delegate", 2),
        ("평일 오전 9시마다 개인 일정 브리핑을 해 주세요.", "briefing", 2),
        ("경쟁사 변화를 계속 감시하다 중요할 때 알려주세요.", "monitor", 2),
    ],
)
async def test_six_main_paths(
    db, client, main_run, configured, account, monkeypatch, text, kind, calls
):
    from langchain.agents import create_agent
    from langchain_community.utilities.duckduckgo_search import DuckDuckGoSearchAPIWrapper
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    from app.agent_runtime.moldy_platform import PROMPT
    from app.agent_runtime.moldy_proposals import first_choice
    from app.models.memory import AgentMemorySettings
    from tests.conftest import make_agent
    from tests.test_moldy_briefings import URL, command
    from tests.test_moldy_delegations import ROUTE, review

    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    if kind == "delegate":
        agent = await make_agent(
            db, name="한별", model_id=configured, runtime_policy={"version": 1}
        )
        db.add(AgentMemorySettings(agent_id=agent.id, memory_policy_override="off"))
        await db.commit()
        data = review(main_run, agent.id)
        card = (await client.post(ROUTE, json=data)).json()
        link = await client.post(
            ROUTE,
            json={
                **data,
                "request_id": str(uuid4()),
                "operation": "link",
                "confirmation_id": card["confirmation_id"],
            },
        )
        assert link.json()["action"] == "next_turn"
    baseline = set(await db.scalars(select(MoldyWork.id)))

    async def created():
        return sorted(
            (row.operation, row.execution_mode)
            for row in await db.scalars(select(MoldyWork))
            if row.id not in baseline
        )

    run, fence = await begin(db, main_run, text)
    tools = tools_for(run)
    assert TOOL in tools
    weather = []

    def results(self, query, max_results, source):
        weather.append(query)
        return [{"link": "https://example.org/weather", "snippet": "18 C"}]

    monkeypatch.setattr(DuckDuckGoSearchAPIWrapper, "results", results)
    args = {"kind": kind}
    if kind == "delegate":
        args.update(researcher="한별")
    elif kind == "briefing":
        args.update(recurrence="weekdays", local_time="09:00")
    elif kind == "weather":
        args = {"query": "서울 날씨"}
    responses = []
    if kind != "direct":
        responses.append(
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "web_search" if kind == "weather" else TOOL,
                        "args": args,
                        "id": "first",
                    }
                ],
            )
        )
    responses.append(AIMessage(content="요청을 확인했습니다."))
    model_calls = []

    class Scripted(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            model_calls.append(messages)
            return super()._generate(messages, *args, **kwargs)

    app = create_agent(
        Scripted(responses=responses),
        tools=[tools[TOOL], tools["web_search"]],
        system_prompt=PROMPT,
    )
    with run_fence_scope(fence):
        out = await app.ainvoke({"messages": [HumanMessage(content=text)]})
    assert len(model_calls) == calls
    assert [m.content for m in model_calls[0] if isinstance(m, HumanMessage)] == [text]
    receipts = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(receipts) == calls - 1
    assert len(weather) == int(kind == "weather")
    if kind not in ("direct", "weather"):
        first = out["messages"][:2]
        assert first_choice({"messages": first}, first[1].tool_calls[0])
        assert not first_choice(out, first[1].tool_calls[0])
        assert isinstance(receipts[0].content, str)
        assert json.loads(receipts[0].content) == {
            "started": False,
            "status": "unsupported" if kind == "monitor" else "confirmation_required",
        }
    await finish(db, run)
    assert not await db.scalar(select(IndependentChatJob.id))
    assert not await db.scalar(select(AgentTrigger.id))
    launch.assert_not_awaited()
    assert await created() == []
    home = (await client.get(HOME)).json()
    item = home.get("proposal")
    if kind in ("direct", "weather"):
        assert not item and not await db.scalar(select(MoldyWork))
        return
    assert item["kind"] == kind and item["source"] == str(run.id)
    if kind == "monitor":
        assert not await db.scalar(select(MoldyWork))
        return
    key = item["request_id"]
    if kind == "briefing":
        assert (item["recurrence"], item["local_time"]) == ("weekdays", "09:00")
        options = await client.post(
            URL, json=command(main_run, "calendars", credential_id=str(account.id))
        )
        plan = {
            "credential_id": str(account.id),
            "calendar_ref": options.json()["calendars"][0]["ref"],
            "timezone": "Asia/Seoul",
            "local_time": "09:00",
            "recurrence": "weekdays",
        }
        check = {**command(main_run, "preview", plan=plan), "request_id": key}
        assert (
            await client.post(URL, json={**check, "plan": {**plan, "local_time": "09:01"}})
        ).status_code == 409
        card = await client.post(URL, json=check)
        assert card.status_code == 200, card.text
        assert not await db.scalar(select(AgentTrigger.id))
        confirm = {
            **check,
            "operation": "confirm",
            "confirmation_id": card.json()["confirmation_id"],
        }
        assert (
            await client.post(URL, json={**confirm, "request_id": str(uuid4())})
        ).status_code == 409
        for _ in range(2):
            assert (await client.post(URL, json=confirm)).status_code == 200
        assert (await db.scalars(select(AgentTrigger))).one().agent_id == run.agent_id
        assert await created() == [("briefing", "schedule")]
        assert not await db.scalar(select(IndependentChatJob.id))
        return
    body = {
        **main_run,
        "request_id": key,
        "typed_args": {"instruction_ref": str(run.id), "format": "text"},
    }
    if kind == "delegate":
        assert item["target_id"] == str(agent.id)
        assert (await client.post(WORK, json=body)).status_code == 409
        data = {**review(body, agent.id), "request_id": key}
        card = await client.post(ROUTE, json=data)
        assert card.json()["action"] == "delegate" and card.json()["instruction"] == text
        assert not await db.scalar(select(IndependentChatJob.id))
        body["typed_args"]["delegation"] = {
            "target_id": str(agent.id),
            "confirmation_id": card.json()["confirmation_id"],
        }
    first = await client.post(WORK, json=body)
    assert first.status_code == 201, first.text
    assert (await client.post(WORK, json=body)).status_code == 200
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.child_agent_id == (agent.id if kind == "delegate" else run.agent_id)
    assert job.parent_run_id == run.id
    assert await created() == (
        [("research.review", "delegation"), ("task.start", "delegated")]
        if kind == "delegate"
        else [("task.start", "self")]
    )
    launch.assert_awaited_once()


@pytest.mark.parametrize("change", ["disabled", "budget", "policy", "message", "revision", "later"])
async def test_unconfirmed_self_proposal_expires_without_starting_work(
    db, client, main_run, monkeypatch, change
):
    from types import SimpleNamespace

    from app.feature_settings import ASYNC_USER_STARTED, with_feature
    from app.models.moldy import MoldyContext
    from app.models.organization import Organization
    from tests.authz.unit_scope_fixture import TEST_ORG_ID
    from tests.test_moldy_result_rules import _require_email_guard

    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    run, fence = await begin(db, main_run, "개인정보가 없는 공개 자료로 심층 조사해 주세요.")
    with run_fence_scope(fence):
        assert "confirmation_required" in await tools_for(run)[TOOL].ainvoke({"kind": "self"})
    await finish(db, run)
    item = (await client.get(HOME)).json()["proposal"]
    if change == "disabled":
        org = await db.get_one(Organization, TEST_ORG_ID)
        org.settings = with_feature(org.settings, ASYNC_USER_STARTED, False)
    elif change == "budget":
        monkeypatch.setattr(
            "app.services.moldy_proposals.my_usage_limit",
            AsyncMock(return_value=SimpleNamespace(is_blocked=True)),
        )
    elif change == "policy":
        await _require_email_guard(db, "block")
    elif change == "message":
        row = (await db.scalars(select(ConversationRunInput).filter_by(run_id=run.id))).one()
        row.input_payload = {"messages": [{"role": "user", "content": "바뀐 지시"}]}
    elif change == "later":
        await begin(db, main_run, "안녕하세요")
    else:
        context = (await db.scalars(select(MoldyContext))).one()
        context.context_revision += 1
    await db.commit()
    assert not (await client.get(HOME)).json().get("proposal")
    req = {
        **main_run,
        "request_id": item["request_id"],
        "typed_args": {"format": "text", "instruction_ref": item["source"]},
    }
    denied = await client.post(WORK, json=req)
    assert denied.status_code in (403, 404, 409), denied.text
    assert not await db.scalar(select(IndependentChatJob.id))
    assert not await db.scalar(select(MoldyWork.id))
    launch.assert_not_awaited()


@pytest.mark.parametrize("rule", ["block", "redact"])
async def test_private_guard_and_unavailable_target_do_not_leave_proposals(
    db, client, main_run, rule
):
    from app.models.moldy import MoldyRequest
    from tests.test_moldy_result_rules import _require_email_guard

    await _require_email_guard(db, rule)
    run, fence = await begin(db, main_run, "문의처 test@example.org 조사")
    with run_fence_scope(fence):
        action = tools_for(run)[TOOL]
        for choice in ({"kind": "self"}, {"kind": "delegate", "researcher": "없는 사람"}):
            assert json.loads(await action.ainvoke(choice)) == {"unavailable": True}
    await finish(db, run)
    assert not (await client.get(HOME)).json().get("proposal")
    assert not await db.scalar(
        select(MoldyRequest).where(MoldyRequest.operation.startswith("suggest."))
    )


async def test_delegation_proposal_withdrawn_on_target_change(db, client, main_run, configured):
    from app.models.memory import AgentMemorySettings
    from tests.conftest import make_agent
    from tests.test_moldy_delegations import ROUTE, review

    agent = await make_agent(db, name="초록", model_id=configured, runtime_policy={"version": 1})
    db.add(AgentMemorySettings(agent_id=agent.id, memory_policy_override="off"))
    await db.commit()
    run, fence = await begin(db, main_run, "초록에게 조사를 맡겨줘")
    with run_fence_scope(fence):
        action = tools_for(run)[TOOL]
        assert json.loads(
            await action.ainvoke({"kind": "delegate", "researcher": "다른 후보"})
        ) == {"unavailable": True}
        assert "confirmation_required" in await action.ainvoke(
            {"kind": "delegate", "researcher": "초록"}
        )
    await finish(db, run)
    item = (await client.get(HOME)).json()["proposal"]
    assert item["target_id"] == str(agent.id)
    from datetime import UTC, datetime

    agent.archived_at = datetime.now(UTC)
    await db.commit()
    page = await client.get(HOME)
    assert not page.json().get("proposal") and "초록" not in page.text
    response = await client.post(
        ROUTE,
        json={
            **review(main_run, agent.id),
            "request_id": item["request_id"],
            "instruction_ref": str(run.id),
        },
    )
    assert response.status_code in (403, 404, 409)
    assert not await db.scalar(select(IndependentChatJob.id))


def test_old_contract_blocked_tool_parallel_or_late_proposal_never_routes():
    from pydantic import ValidationError

    from app.agent_runtime.moldy_proposals import ProposalRequest, first_choice
    from app.guardrails.tool_risk import ToolRiskPolicy
    from tests.test_moldy_platform import root_tools

    assert TOOL not in root_tools().names
    blocked = prepared_tool_set(
        [],
        create_tool=lambda _: None,
        allow_mcp=False,
        stored_policy=True,
        main_read=read,
        main_tools=True,
        main_proposals=True,
        company_policy=ToolRiskPolicy(actions={"read_only": "block"}),
    )
    assert TOOL not in blocked.names
    with pytest.raises(ValidationError):
        ProposalRequest.model_validate({"kind": "self", "target_id": str(uuid4())})
    with pytest.raises(ValidationError):
        ProposalRequest.model_validate(
            {"kind": "briefing", "recurrence": "daily", "local_time": "24:01"}
        )
    call = {"id": "suggest", "args": {"kind": "self"}, "name": TOOL}
    second = {"id": "other", "args": {}, "name": "web_search"}
    user = HumanMessage(content="hello")
    assert not first_choice(
        {"messages": [user, AIMessage(content="", tool_calls=[call, second])]}, call
    )
    assert not first_choice(
        {
            "messages": [
                user,
                AIMessage(content="", tool_calls=[second]),
                ToolMessage(content="untrusted suggestion", tool_call_id="other"),
                AIMessage(content="", tool_calls=[call]),
            ]
        },
        call,
    )


@pytest.mark.parametrize(
    ("name", "arguments", "valid"),
    [
        (
            TOOL,
            {
                "kind": "self",
                "researcher": "wrong-target",
                "recurrence": "daily",
                "local_time": "16:00",
            },
            False,
        ),
        (TOOL, {"kind": "briefing", "recurrence": "daily"}, False),
        ("moldy_platform_read", {"kind": "usage", "since": "wrong-target"}, False),
        ("moldy_visualize", {"kind": "bar", "points": []}, False),
        (TOOL, {"kind": "self"}, True),
    ],
)
async def test_main_schema_errors_before_dispatch(
    db: AsyncSession,
    client: AsyncClient,
    main_run: dict,
    name: str,
    arguments: dict,
    valid: bool,
) -> None:
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
    from app.models.conversation_run import ConversationRunToolReceipt
    from app.models.moldy import MoldyRequest

    class Scripted(FakeMessagesListChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
            return self

    text = "도서를 심층 조사해 줘." if valid else "수요일 오후 4시 독서 모임 안내문을 써 줘."
    run, fence = await begin(db, main_run, text)
    answer = "제안을 확인해 주세요." if valid else "수요일 오후 4시에 독서 모임이 열립니다."
    call = {"id": "tool-1", "name": name, "args": arguments}
    agent = create_agent(
        Scripted(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content=answer)]),
        tools=[tools_for(run)[name]],
        middleware=[RecoveryToolMiddleware()],
    )
    with run_fence_scope(fence):
        result = await agent.ainvoke({"messages": [HumanMessage(content=text)]})
    (response,) = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert response.tool_call_id == "tool-1" and response.name == name
    assert response.status == ("success" if valid else "error")
    assert isinstance(response.content, str) and "wrong-target" not in response.content
    data = json.loads(response.content)
    assert data["started"] is False
    assert result["messages"][-1].content == answer
    receipt = await db.scalar(
        select(ConversationRunToolReceipt).where(ConversationRunToolReceipt.run_id == run.id)
    )
    request = await db.scalar(select(MoldyRequest).where(MoldyRequest.request_id == run.id))
    if valid:
        assert data["status"] == "confirmation_required"
        assert request is not None and receipt is not None and receipt.status == "completed"
    else:
        assert data["error"] == "invalid_main_arguments"
        assert request is None and receipt is None
    await finish(db, run)
    assert bool((await client.get(HOME)).json().get("proposal")) is valid
    assert not await db.scalar(select(IndependentChatJob.id))
    assert not await db.scalar(select(MoldyWork.id))
    assert not await db.scalar(select(AgentTrigger.id))
