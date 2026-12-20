"""히든 런타임 에이전트(runtime_profile != 'standard') 노출 차단 계약 (스펙 AD-1).

M1 전수 grep으로 확정한 표면: 에이전트 목록/요약, 채팅 네비게이터,
usage per-agent breakdown, 일일 집계(agent축), Agent API 배포 후보,
서브에이전트 연결 검증. 변조(PUT/DELETE)는 enumeration-safe 404.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import CurrentUser
from app.models.agent import (
    AGENT_RUNTIME_PROFILE_SKILL_BUILDER,
    AGENT_RUNTIME_PROFILE_STANDARD,
    Agent,
)
from app.models.conversation import Conversation
from app.models.model import Model
from app.models.token_usage import TokenUsage
from app.services.usage_aggregate import get_daily_spend
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID

pytestmark = pytest.mark.asyncio


def _own_usage(agent: Agent, day: date, tokens_in: int, tokens_out: int) -> TokenUsage:
    """The user's own billed usage (agent breakdowns read ``token_usages``, F-14)."""
    return TokenUsage(
        conversation_id=uuid.uuid4(),
        agent_id=agent.id,
        caller_user_id=TEST_USER_ID,
        model_name="m",
        prompt_tokens=tokens_in,
        completion_tokens=tokens_out,
        total_tokens=tokens_in + tokens_out,
        created_at=datetime.combine(day, datetime.min.time()).replace(hour=12),
    )


async def _seed_agents(db: AsyncSession) -> tuple[Agent, Agent]:
    """표준 에이전트 1 + 히든(skill_builder) 에이전트 1을 만든다."""

    await ensure_unit_scope(
        db, CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test User")
    )
    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()

    standard = Agent(
        user_id=TEST_USER_ID,
        name="Visible Agent",
        system_prompt="You are visible.",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    hidden = Agent(
        user_id=TEST_USER_ID,
        name="Hidden Builder",
        system_prompt="You are hidden.",
        model_id=model.id,
        runtime_profile=AGENT_RUNTIME_PROFILE_SKILL_BUILDER,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add_all([standard, hidden])
    await db.commit()
    await db.refresh(standard)
    await db.refresh(hidden)
    return standard, hidden


async def test_default_runtime_profile_is_standard(db: AsyncSession) -> None:
    standard, hidden = await _seed_agents(db)
    assert standard.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD
    assert hidden.runtime_profile == AGENT_RUNTIME_PROFILE_SKILL_BUILDER


async def test_agent_list_and_summary_exclude_hidden(client: AsyncClient, db: AsyncSession) -> None:
    standard, hidden = await _seed_agents(db)

    listed = await client.get("/api/agents")
    assert listed.status_code == 200
    ids = {row["id"] for row in listed.json()}
    assert str(standard.id) in ids
    assert str(hidden.id) not in ids

    summary = await client.get("/api/agents/summary")
    assert summary.status_code == 200
    summary_ids = {row["id"] for row in summary.json()}
    assert str(standard.id) in summary_ids
    assert str(hidden.id) not in summary_ids


async def test_get_single_hidden_agent_still_readable(
    client: AsyncClient, db: AsyncSession
) -> None:
    """빌더 챗 서피스가 에이전트 메타를 읽어야 하므로 GET 단건은 열어 둔다."""

    _, hidden = await _seed_agents(db)

    response = await client.get(f"/api/agents/{hidden.id}")
    assert response.status_code == 200
    assert response.json()["id"] == str(hidden.id)


async def test_put_delete_hidden_agent_return_404(client: AsyncClient, db: AsyncSession) -> None:
    standard, hidden = await _seed_agents(db)

    put = await client.put(f"/api/agents/{hidden.id}", json={"name": "tampered"})
    assert put.status_code == 404

    delete = await client.delete(f"/api/agents/{hidden.id}")
    assert delete.status_code == 404

    missing = await client.put(f"/api/agents/{uuid.uuid4()}", json={"name": "x"})
    assert missing.status_code == 404
    assert missing.json() == put.json()

    survivor = await db.get(Agent, hidden.id)
    assert survivor is not None and survivor.name == "Hidden Builder"
    ok = await client.put(f"/api/agents/{standard.id}", json={"name": "renamed"})
    assert ok.status_code == 200


async def test_navigator_excludes_hidden_agent_conversations(
    client: AsyncClient, db: AsyncSession
) -> None:
    standard, hidden = await _seed_agents(db)
    db.add_all(
        [
            Conversation(
                agent_id=standard.id,
                title="visible talk",
                source="ui",
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                user_id=standard.user_id,
                agent_name_snapshot=standard.name,
                last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
            ),
            Conversation(
                agent_id=hidden.id,
                title="builder talk",
                source="ui",
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                user_id=hidden.user_id,
                agent_name_snapshot=hidden.name,
                last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
            ),
        ]
    )
    await db.commit()

    page = await client.get("/api/conversations/page", params={"limit": 50})
    assert page.status_code == 200
    titles = {item["title"] for item in page.json()["items"]}
    assert "visible talk" in titles
    assert "builder talk" not in titles


async def test_usage_summary_by_agent_excludes_hidden(
    client: AsyncClient, db: AsyncSession
) -> None:
    standard, hidden = await _seed_agents(db)
    today = datetime.now(UTC).date()
    db.add_all([_own_usage(standard, today, 10, 5), _own_usage(hidden, today, 100, 50)])
    await db.commit()

    summary = await client.get("/api/usage/summary")
    assert summary.status_code == 200
    by_agent_ids = {row["agent_id"] for row in summary.json()["by_agent"]}
    assert str(standard.id) in by_agent_ids
    assert str(hidden.id) not in by_agent_ids


async def test_daily_spend_agent_axis_excludes_hidden(db: AsyncSession) -> None:
    standard, hidden = await _seed_agents(db)
    day = date(2026, 7, 1)
    db.add_all([_own_usage(standard, day, 10, 5), _own_usage(hidden, day, 100, 50)])
    await db.commit()

    rows = await get_daily_spend(
        db,
        user_id=TEST_USER_ID,
        target_kind="agent",
        from_date=day,
        to_date=day,
        group_by="target",
    )
    target_ids = {str(row["target_id"]) for row in rows}
    assert str(standard.id) in target_ids
    assert str(hidden.id) not in target_ids

    date_rows = await get_daily_spend(
        db,
        user_id=TEST_USER_ID,
        target_kind="agent",
        from_date=day,
        to_date=day,
        group_by="date",
    )
    assert len(date_rows) == 1
    assert date_rows[0]["total_tokens_in"] == 10


async def test_deployment_candidates_exclude_hidden(client: AsyncClient, db: AsyncSession) -> None:
    standard, hidden = await _seed_agents(db)

    response = await client.get("/api/agent-api/deployment-candidates")
    assert response.status_code == 200
    candidate_ids = {row["agent_id"] for row in response.json()}
    assert str(standard.id) in candidate_ids
    assert str(hidden.id) not in candidate_ids


async def test_hidden_agent_rejected_as_sub_agent(client: AsyncClient, db: AsyncSession) -> None:
    standard, hidden = await _seed_agents(db)

    response = await client.put(
        f"/api/agents/{standard.id}",
        json={"sub_agent_ids": [str(hidden.id)]},
    )
    assert response.status_code == 400


async def test_hidden_agent_absent_from_assistant_subagent_listing(
    db: AsyncSession,
) -> None:
    import json
    from unittest.mock import patch

    from app.agent_runtime.assistant.tools.read_tools import build_read_tools
    from tests.conftest import TestSession

    standard, hidden = await _seed_agents(db)
    other = Agent(
        user_id=TEST_USER_ID,
        name="Other Standard",
        system_prompt="visible candidate",
        model_id=standard.model_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(other)
    await db.commit()

    with patch(
        "app.agent_runtime.assistant.tools.read_tools.async_session_factory",
        TestSession,
    ):
        tools = build_read_tools(db, standard.id, unit_context(TEST_USER_ID))
        tool = next(t for t in tools if t.name == "list_available_subagents")
        items = json.loads(await tool.ainvoke({}))

    ids = {item["id"] for item in items}
    assert str(other.id) in ids
    assert str(hidden.id) not in ids


async def test_hidden_agent_favorite_and_image_mutations_return_404(
    client: AsyncClient, db: AsyncSession
) -> None:
    """R 재검 회귀: PUT/DELETE 외 뮤테이션(favorite/image)도 히든 에이전트에는
    enumeration-safe 404 — UUID를 알아도 변조 불가."""

    _standard, hidden = await _seed_agents(db)

    favorite = await client.patch(f"/api/agents/{hidden.id}/favorite")
    assert favorite.status_code == 404

    image = await client.post(f"/api/agents/{hidden.id}/image")
    assert image.status_code == 404

    from app.services.tenants.versioning import etag
    from tests.agent_avatar_support import upload_image

    upload = await upload_image(client, hidden.id, etag(hidden.updated_at), 0)
    assert upload.status_code == 404
    outfit = await client.put(
        f"/api/agents/{hidden.id}/appearance", json={"expected_version": 0, "appearance": None}
    )
    assert outfit.status_code == 404
    assert (await client.get(f"/api/agents/{hidden.id}/appearance")).status_code == 404


@pytest.mark.parametrize("variant", ["original", "preview"])
async def test_hidden_agent_image_matches_missing_image(
    client: AsyncClient, db: AsyncSession, variant: str
) -> None:
    _standard, hidden = await _seed_agents(db)
    missing = await client.get(f"/api/agents/{uuid.uuid4()}/image", params={"variant": variant})
    image = await client.get(f"/api/agents/{hidden.id}/image", params={"variant": variant})
    assert image.status_code == missing.status_code == 404
    assert image.json()["error"]["code"] == missing.json()["error"]["code"] == "IMAGE_NOT_FOUND"


async def test_hidden_agent_detail_never_links_an_image_its_route_refuses(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    standard, hidden = await _seed_agents(db)
    for agent in (standard, hidden):
        folder = tmp_path / str(agent.id)
        folder.mkdir()
        (folder / "avatar.png").write_bytes(b"png")
    detail = await client.get(f"/api/agents/{hidden.id}")
    visible = await client.get(f"/api/agents/{standard.id}")
    assert detail.status_code == visible.status_code == 200
    assert detail.json()["image_url"] is None
    assert visible.json()["image_url"].startswith(f"/api/agents/{standard.id}/image")
    image = await client.get(f"/api/agents/{hidden.id}/image")
    assert image.status_code == 404

    from types import SimpleNamespace

    from app.routers.conversation_crud import _conversation_with_agent_response
    from app.services.agent_image_paths import visible_agent_image_url
    from app.services.share_public_view import shared_conversation_view

    assert visible_agent_image_url(hidden) is None
    assert visible_agent_image_url(standard) == visible.json()["image_url"]
    conversation = Conversation(
        agent_id=hidden.id,
        title="c",
        source="ui",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=hidden.user_id,
        agent_name_snapshot=hidden.name,
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(conversation)
    await db.flush()
    await db.refresh(conversation)
    from app.models.share_link import ShareLink

    link = ShareLink(share_token="t", created_at=conversation.created_at)
    for agent, linked in ((hidden, False), (standard, True)):
        share = shared_conversation_view(link, conversation, agent, [], [])
        assert (share.agent.image_url is not None) is linked
    conversation.agent = hidden
    titles = SimpleNamespace(policy=None, title=_same_title)
    brief = await _conversation_with_agent_response(conversation, titles)  # type: ignore[arg-type]
    assert brief.agent is not None and brief.agent.image_url is None


async def _same_title(title: str | None) -> str | None:
    return title


async def test_hidden_agent_excluded_from_blueprint_name_resolution(
    db: AsyncSession,
) -> None:
    """R 재검 회귀: 블루프린트의 이름 기반 서브에이전트 해석이 히든 에이전트와
    이름이 충돌해도 히든을 결선하지 않는다."""

    from app.exceptions import ValidationError
    from app.services.agent_blueprint_service import _resolve_sub_agent_ids

    standard, hidden = await _seed_agents(db)
    with pytest.raises(ValidationError):
        await _resolve_sub_agent_ids(
            db,
            capabilities={"subagents": [{"name": hidden.name, "position": 0}]},
            context=unit_context(TEST_USER_ID),
        )

    twin = Agent(
        user_id=TEST_USER_ID,
        name=hidden.name,
        system_prompt="standard twin",
        model_id=standard.model_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(twin)
    await db.commit()
    resolved_twin = await _resolve_sub_agent_ids(
        db,
        capabilities={"subagents": [{"name": hidden.name, "position": 0}]},
        context=unit_context(TEST_USER_ID),
    )
    assert resolved_twin == [twin.id]
