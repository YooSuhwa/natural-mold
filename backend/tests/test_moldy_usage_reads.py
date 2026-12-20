"""User-facing platform reads must agree with the active organization's live account."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import OperationalError

from app.agent_runtime.moldy_platform import ReadRequest, tool
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.feature_settings import CHAT_PAST_CONVERSATIONS, with_feature
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.daily_spend_user import DailySpendUser
from app.models.organization import Organization, OrganizationMember, Tenant
from app.services import tenant_usage
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.moldy_platform import read
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

pytestmark = pytest.mark.asyncio
SCOPE = {"tenant_id": TEST_TENANT_ID, "org_id": TEST_ORG_ID, "user_id": TEST_USER_ID}


@pytest.fixture
async def active_main(db, main_run):
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="요금과 최근 작업 확인",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-1a-read")
    await db.commit()
    return run


async def test_live_usage_distinguishes_week_month_shared_zero_and_unlimited(
    db, active_main, monkeypatch
):
    moment = datetime(2026, 12, 4, tzinfo=UTC)
    service = tenant_usage.my_usage_limit

    async def live(session, ctx):
        return await service(session, ctx, now=moment)

    monkeypatch.setattr(tenant_usage, "my_usage_limit", live)
    request = ReadRequest(kind="usage")
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    org = await db.get_one(Organization, TEST_ORG_ID)
    for org_id, user_id, when, cost, tokens in (
        (TEST_ORG_ID, TEST_USER_ID, date(2026, 12, 2), "12.5", 12500),
        (TEST_ORG_ID, TEST_USER_ID, date(2026, 11, 30), "1", 1000),
        (TEST_ORG_ID, uuid4(), date(2026, 12, 2), "2.5", 90),
        (uuid4(), TEST_USER_ID, date(2026, 12, 2), "88", 88000),
    ):
        db.add(
            DailySpendUser(
                tenant_id=TEST_TENANT_ID,
                org_id=org_id,
                user_id=user_id,
                date=when,
                total_cost_usd=Decimal(cost),
                total_tokens_in=tokens,
                request_count=1,
            )
        )
    await db.commit()
    uncapped = (await read(db, active_main, request))["usage"]
    assert uncapped["available_amount"] is None and uncapped["periods"] == []
    assert uncapped["month_totals"]["total_tokens"] == 12500
    assert Decimal(uncapped["month_totals"]["cost_usd"]) == Decimal("12.5")
    org.monthly_spend_limit = Decimal(40)
    member.weekly_spend_limit = Decimal("13.5")
    member.monthly_spend_limit = Decimal(35)
    await db.commit()
    result = await read(db, active_main, request)
    assert result["url"] == "/settings/usage"
    budget = result["usage"]
    assert (
        not {"org_id", "blocked", "blocked_scope", "limit", "remaining", "used", "resets_at"}
        & budget.keys()
    )
    assert budget["is_blocked"] and Decimal(budget["available_amount"]) == 0
    assert budget["blocking_reasons"] == ["week"]
    assert budget["retry_at"] == "2026-12-07T00:00:00Z"
    assert budget["month_totals"]["resets_at"] == "2027-01-01T00:00:00Z"
    week, month = budget["periods"]
    assert week["remaining_percent"] == "0.0"
    assert month["remaining_percent"] == "64.3"
    assert budget["currency"] == "USD"
    member.weekly_spend_limit = Decimal(35)
    org.monthly_spend_limit = Decimal(16)
    await db.commit()
    shared = (await read(db, active_main, request))["usage"]
    assert shared["available_reason"] == "shared" and Decimal(shared["available_amount"]) == 1
    assert shared["periods"][1]["remaining_percent"] == "64.3"
    assert len(shared["periods"]) == 2 and not shared["is_blocked"]
    member.weekly_spend_limit = Decimal(0)
    await db.commit()
    zero = (await read(db, active_main, request))["usage"]
    assert zero["recovery"] == "policy_change" and zero["retry_at"] is None
    assert "remaining_percent" not in zero["periods"][0]
    member.weekly_spend_limit = Decimal("20")
    db.add(
        DailySpendUser(
            **SCOPE, date=date(2026, 12, 3), total_cost_usd=Decimal("6.29"), request_count=1
        )
    )
    await db.commit()
    tied = (await read(db, active_main, request))["usage"]["periods"][0]
    assert Decimal(tied["remaining"]) == Decimal("0.21")
    assert tied["remaining_percent"] == "1.1"


@pytest.mark.parametrize(
    "error", [TimeoutError(), OperationalError("private SQL", {}, RuntimeError())]
)
async def test_one_failed_usage_lookup_preserves_other_tools(db, active_main, monkeypatch, error):
    fence = claim_run_owner(active_main, "moldy-eg-1a-read")
    await db.commit()
    lookup = tool(read)

    async def unavailable(*args, **kwargs):
        raise error

    with run_fence_scope(fence):
        with monkeypatch.context() as patch:
            patch.setattr(tenant_usage, "my_usage_limit", unavailable)
            assert json.loads(await lookup.ainvoke({"kind": "usage"})) == {"unavailable": True}
            approvals = json.loads(await lookup.ainvoke({"kind": "approvals"}))
            assert approvals["pending"] == 0
            for kind in ("agent", "waiting", "running", "failed"):
                assert "items" in json.loads(await lookup.ainvoke({"kind": kind}))
        assert "usage" in json.loads(await lookup.ainvoke({"kind": "usage"}))


@pytest.fixture
async def sessions(db, active_main, configured):
    org = await db.get_one(Organization, TEST_ORG_ID)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    for obj in (org, tenant):
        obj.settings = with_feature(obj.settings, CHAT_PAST_CONVERSATIONS, True)
    when = datetime(2026, 12, 1, 9)
    result = []
    for index in range(7):
        agent = Agent(**SCOPE, name=f"담당 {index}", model_id=configured, system_prompt="비공개")
        db.add(agent)
        await db.flush()
        chat = Conversation(
            **SCOPE,
            agent_id=agent.id,
            agent_name_snapshot=agent.name,
            last_activity_at=when,
            source="ui",
            title="동일한 제목" if index < 2 else f"자료 {index}",
        )
        db.add(chat)
        await db.flush()
        run = ConversationRun(
            **SCOPE,
            agent_id=agent.id,
            conversation_id=chat.id,
            input_preview="비공개",
            started_at=when + timedelta(days=index),
            run_source="CHAT",
            invoker_type="user",
            source="chat",
            status="completed",
        )
        db.add(run)
        result.append((chat, run))
    await db.commit()
    return result


@pytest.mark.parametrize(
    ("selector", "indices"),
    [
        ("title", [1, 0]),
        ("compact", [1, 0]),
        ("wide", [2]),
        ("id", [0]),
        ("date", [2, 1]),
        ("agent", [2]),
        ("missing", []),
    ],
)
async def test_private_session_filters_apply_before_limit(
    db, active_main, sessions, selector, indices
):
    options = {
        "title": {"query": "동일한 제목"},
        "compact": {"query": "동일한제목"},
        "wide": {"query": "자료 ２"},
        "id": {"query": str(sessions[0][0].id)},
        "date": {"since": "2026-12-02T18:00:00+09:00", "as_of": "2026-12-03T18:00:00+09:00"},
        "agent": {"query": "담당 2"},
        "missing": {"query": "일치하지 않는 조건"},
    }
    result = await read(
        db,
        active_main,
        ReadRequest.model_validate({"kind": "recent_sessions", **options[selector]}),
    )
    assert [item["url"] for item in result["items"]] == [
        f"/agents/{sessions[i][0].agent_id}/conversations/{sessions[i][0].id}" for i in indices
    ]
    assert not result["more"]
    assert "비공개" not in str(result)


async def test_private_session_rank_uses_real_user_turns_only(db, active_main, sessions):
    chat, initial = sessions[0]
    _, automatic = sessions[6]
    automatic.metadata_json = {"inbox_source": "subagent_result"}
    sessions[5][1].metadata_json = {"goal_followup_input_id": str(uuid4())}
    sessions[4][1].metadata_json = {"team_reply_resume": {"question": "hidden"}}
    sessions[3][1].source = "regenerate"
    for original in (automatic, initial):
        db.add(
            ConversationRun(
                **SCOPE,
                agent_id=original.agent_id,
                conversation_id=original.conversation_id,
                input_preview="원본",
                started_at=original.started_at + timedelta(days=8),
                run_source="CHAT",
                invoker_type="user",
                source="resume",
                parent_run_id=original.id,
                status="completed",
            )
        )
    await db.commit()
    result = await read(db, active_main, ReadRequest(kind="recent_sessions"))
    assert [row["title"] for row in result["items"]] == [
        chat.title,
        "자료 3",
        "자료 2",
        "동일한 제목",
    ]
    assert result["items"][0]["url"].endswith(str(chat.id))
    assert not result["more"]


async def test_private_recent_sessions_hide_other_actors_and_non_chat_sources(
    db, active_main, sessions
):
    chat, run = sessions[6]
    chat.user_id = run.user_id = uuid4()
    chat, run = sessions[5]
    chat.org_id = run.org_id = uuid4()
    sessions[4][1].invoker_type = "agent"
    sessions[3][0].source = "room"
    sessions[2][1].run_source = "TRIGGER"
    await db.commit()
    request = ReadRequest(kind="recent_sessions")
    result = await read(db, active_main, request)
    assert [item["url"].split("/")[-1] for item in result["items"]] == [
        str(sessions[i][0].id) for i in (1, 0)
    ]
    assert not result["more"]
    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    assert await read(db, active_main, request) == {"unavailable": True}
    assert "usage" in await read(db, active_main, ReadRequest(kind="usage"))


async def test_budget_timeout_does_not_suppress_lost_run_ownership(db, active_main, monkeypatch):
    from app.agent_runtime import moldy_platform

    fence = claim_run_owner(active_main, "moldy-eg-1a-read")
    await db.commit()

    async def unavailable(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(moldy_platform, "lock_run_fence", unavailable)
    with run_fence_scope(fence), pytest.raises(TimeoutError):
        await tool(read).ainvoke({"kind": "usage"})


@pytest.mark.parametrize(
    ("kind", "status"), [("running", "running"), ("waiting", "interrupted"), ("failed", "failed")]
)
async def test_status_reads_keep_current_actor_and_org(db, active_main, sessions, kind, status):
    own, other = sessions[0][1], sessions[1][1]
    chat = sessions[1][0]
    own.status = other.status = status
    chat.org_id = other.org_id = uuid4()
    own.created_at = datetime(2026, 11, 30, 23, 59, 59)
    other.created_at = datetime(2026, 12, 1)
    if kind == "waiting":
        for item in (own, other):
            db.add(
                ApprovalRequest(
                    tenant_id=item.tenant_id,
                    org_id=item.org_id,
                    run_id=item.id,
                    conversation_id=item.conversation_id,
                    source="chat",
                    interrupt_id="approval",
                    subject_user_id=item.user_id,
                    decider_user_id=item.user_id,
                    args_digest="x" * 64,
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
    await db.commit()
    page = await read(db, active_main, ReadRequest.model_validate({"kind": kind}))
    assert page == {
        "url": "/approvals",
        "items": [{"created_at": "2026-11-30T23:59:59+00:00", "status": status}],
    }
    if kind == "waiting":
        approvals = await read(db, active_main, ReadRequest(kind="approvals"))
        assert approvals == {"url": "/approvals", "pending": 1}


async def test_my_active_run_is_not_displaced_by_newer_calls_on_my_agent(db, active_main, sessions):
    chat, own = sessions[0]
    own.status = "running"
    own.created_at = datetime(2026, 11, 1)
    for i in range(21):
        peer = uuid4()
        conversation = Conversation(
            user_id=peer,
            org_id=chat.org_id,
            tenant_id=chat.tenant_id,
            agent_id=chat.agent_id,
            agent_name_snapshot=chat.agent_name_snapshot,
            last_activity_at=own.created_at,
            title="비공개",
        )
        db.add(conversation)
        await db.flush()
        db.add(
            ConversationRun(
                user_id=peer,
                org_id=chat.org_id,
                tenant_id=chat.tenant_id,
                agent_id=chat.agent_id,
                conversation_id=conversation.id,
                status="running",
                run_source="CHAT",
                source="chat",
                invoker_type="user",
                created_at=own.created_at + timedelta(minutes=i + 1),
            )
        )
    await db.commit()
    result = await read(db, active_main, ReadRequest(kind="running"))
    assert len(result["items"]) == 1
    assert result["items"][0]["created_at"] == "2026-11-01T00:00:00+00:00"
