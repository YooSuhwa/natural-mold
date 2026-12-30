from uuid import uuid4

from sqlalchemy import func, select

from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.agent import Agent
from app.models.moldy import MoldyProfile
from app.models.organization import Organization
from tests.authz.unit_scope_fixture import TEST_ORG_ID
from tests.conftest import TEST_USER_ID
from tests.test_moldy_sessions import configured as configured

SEARCH = "/api/moldy/candidates/search"


async def test_search_before_start_filters_before_ranking_and_keeps_distinct_ids(
    client, db, configured
):
    scope = {
        "user_id": TEST_USER_ID,
        "org_id": TEST_ORG_ID,
        "model_id": configured,
        "system_prompt": "not a subtitle",
    }
    org = await db.get_one(Organization, TEST_ORG_ID)

    def agent(name, **extra):
        return Agent(**scope, name=name, tenant_id=org.tenant_id, **extra)

    exact = [agent("Ｆｌｅｅｔ 리서처"), agent("Fleet리서처")]
    hidden = agent("Fleet리서처", is_moldy_managed=True)
    other = agent("다른 사람", description="Fleet 리서처")
    db.add_all([*exact, hidden, other, *[agent(f"Fleet 리서처 {i}") for i in range(21)]])
    await db.commit()
    body = {"trigger": "@", "query": "  fLEE t 리서처  ", "kinds": ["agent"]}
    first = await client.post(SEARCH, json=body)
    assert first.status_code == 200, first.text
    data = first.json()
    assert len(data["items"]) == 20 and data["next_cursor"]
    assert {row["id"] for row in data["items"][:2]} == {str(row.id) for row in exact}
    second = (await client.post(SEARCH, json={**body, "cursor": data["next_cursor"]})).json()
    items = data["items"] + second["items"]
    assert len({row["id"] for row in items}) == len(items) == 24
    assert str(hidden.id) not in str(items)
    assert "not a subtitle" not in str(items)
    assert items[-1]["id"] == str(other.id)
    assert all(row["allowed_intents"] == ["view"] for row in items)
    assert (
        await client.post(SEARCH, json={**body, "cursor": data["next_cursor"], "query": "changed"})
    ).status_code == 409
    assert await db.scalar(select(func.count()).select_from(MoldyProfile)) == 0
    assert (
        await client.post(SEARCH, json={**body, "conversation_id": str(uuid4())})
    ).status_code == 404
    assert (await client.post(SEARCH, json={**body, "user_id": str(uuid4())})).status_code == 422
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.post(SEARCH, json=body)).status_code == 404
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert (await client.post(SEARCH, json=body)).json() == data


async def test_private_recent_titles_and_past_conversation_setting(db, client, configured):
    from datetime import UTC, datetime

    from app.feature_settings import CHAT_PAST_CONVERSATIONS
    from app.models.conversation import Conversation
    from tests.test_moldy_sessions import SESSIONS, request

    org = await db.get_one(Organization, TEST_ORG_ID)
    from app.models.organization import Tenant

    tenant = await db.get_one(Tenant, org.tenant_id)
    tenant.settings = with_feature(tenant.settings, CHAT_PAST_CONVERSATIONS, True)
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, True)
    agent = Agent(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=org.tenant_id,
        model_id=configured,
        system_prompt="hidden",
        name="리서처",
    )
    db.add(agent)
    await db.flush()
    for source in ("ui", "draft", "independent_job"):
        db.add(
            Conversation(
                user_id=TEST_USER_ID,
                tenant_id=org.tenant_id,
                org_id=TEST_ORG_ID,
                agent_id=agent.id,
                agent_name_snapshot=agent.name,
                source=source,
                title="Fleet " + source,
                last_activity_at=datetime.now(UTC),
            )
        )
    await db.commit()
    body = {"trigger": "+", "query": "Fleet"}
    result = await client.post(SEARCH, json=body)
    assert result.status_code == 200, result.text
    rows = result.json()["items"]
    assert [r["kind"] for r in rows] == ["conversation", "agent"]
    assert rows[1]["evidence_ref"] == rows[0]["id"]
    assert rows[0]["label"] == "Fleet ui"
    natural = {**body, "query": "지난번 Fleet 세션을 맡았던 에이전트 찾아줘"}
    assert (await client.post(SEARCH, json=natural)).json()["items"] == rows
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    assert (await client.post(SEARCH, json=body)).json()["items"] == []
    assert (await client.post(SEARCH, json=natural)).json()["items"] == []
    assert (await client.post(SESSIONS, json=request())).status_code == 200
    assert [
        r["label"] for r in (await client.post(SEARCH, json={"trigger": "@"})).json()["items"]
    ] == ["리서처"]


async def test_recent_conversations_and_agents_follow_the_last_message(db, client, configured):
    from datetime import UTC, datetime

    from app.feature_settings import CHAT_PAST_CONVERSATIONS
    from app.models.conversation import Conversation
    from app.models.organization import Tenant

    org = await db.get_one(Organization, TEST_ORG_ID)
    tenant = await db.get_one(Tenant, org.tenant_id)
    for owner in (tenant, org):
        owner.settings = with_feature(owner.settings, CHAT_PAST_CONVERSATIONS, True)
    scope = {"user_id": TEST_USER_ID, "org_id": org.id, "tenant_id": org.tenant_id}
    for name, wrote, renamed in (("written", 9, 9), ("renamed", 1, 28)):
        agent = Agent(**scope, model_id=configured, system_prompt="p", name=f"Fleet {name}")
        db.add(agent)
        await db.flush()
        db.add(
            Conversation(
                **scope,
                agent_id=agent.id,
                agent_name_snapshot=agent.name,
                source="ui",
                title=f"Fleet chat {name}",
                last_activity_at=datetime(2026, 6, wrote, tzinfo=UTC),
                updated_at=datetime(2026, 6, renamed),
            )
        )
    await db.commit()
    for kind in ("conversation", "agent"):
        found = await client.post(SEARCH, json={"trigger": "+", "query": "Fleet", "kinds": [kind]})
        labels = [row["label"].split()[-1] for row in found.json()["items"]]
        assert labels == ["written", "renamed"], kind


async def test_natural_role_lookup_returns_candidates_without_writing_or_revealing_prompts(
    client, db, configured
):
    org = await db.get_one(Organization, TEST_ORG_ID)
    for i, desc in enumerate(
        ["지역별 날씨 예보", "매일 날씨와 강수량을 알려 줍니다", "일정 요약", "weather forecasts"]
    ):
        db.add(
            Agent(
                user_id=TEST_USER_ID,
                org_id=org.id,
                tenant_id=org.tenant_id,
                model_id=configured,
                name=f"도우미 {i}",
                description=desc,
                system_prompt="비공개 날씨 분석",
            )
        )
    await db.commit()

    async def find(q):
        result = await client.post(
            SEARCH, json={"trigger": "+", "intent_hint": "view", "kinds": ["agent"], "query": q}
        )
        assert result.status_code == 200, result.text
        rows = result.json()["items"]
        assert all(
            item["allowed_intents"] == ["view"] and not item["evidence_ref"] for item in rows
        )
        return {item["label"] for item in rows}

    assert await find("날씨를 알려 주는 에이전트를 찾아 줘") == {"도우미 0", "도우미 1"}
    assert await find("Find an agent for the weather") == {"도우미 3"}
    assert await find("Find a weather helper") == {"도우미 3"}
    assert await find("강수량 도우미") == {"도우미 1"}
    assert await find("날씨 정보") == {"도우미 0", "도우미 1"}
    assert await find("weather information") == {"도우미 3"}
    assert await find("날씨와 환율 정보") == set()
    assert await find("정보") == set()
    literal = await client.post(
        SEARCH, json={"query": "날씨 정보", "trigger": "@", "kinds": ["agent"]}
    )
    assert literal.status_code == 200 and literal.json()["items"] == []
    assert await find("weather 도우미를 찾아 줘") == {"도우미 3"}
    assert await find("weather calendar helper") == set()
    assert await find("날씨와 환율을 알려 줘") == set()
    assert await find("그때 그 에이전트를 찾아 줘") == set()
    assert await find("비공개") == set()
    assert not await db.scalar(select(MoldyProfile))
