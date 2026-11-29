from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from tests.conftest import seed_agent


async def _seed_agent(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    _user, _model, agent = await seed_agent(
        db,
        name="Memory Agent",
        system_prompt="You remember useful preferences.",
    )
    conversation = Conversation(
        agent_id=agent.id,
        user_id=agent.user_id,
        org_id=agent.org_id,
        tenant_id=agent.tenant_id,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
        title="Memory Test",
    )
    db.add(conversation)
    await db.commit()
    return agent.id, conversation.id


@pytest.mark.asyncio
async def test_user_memory_settings_default_and_patch(client: AsyncClient) -> None:
    response = await client.get("/api/me/memory-settings")

    assert response.status_code == 200
    assert response.json() == {
        "memory_enabled": True,
        "memory_read_enabled": True,
        "memory_write_policy": "ask",
        "allowed_scopes": "both",
        "trigger_memory_write_policy": "off",
        # Plan 15 (5.11): no chosen mode yet; the tenant default applies.
        "approval_mode": None,
        "approval_axes": None,
        "consolidation_enabled": True,
    }

    response = await client.patch(
        "/api/me/memory-settings",
        json={
            "memory_write_policy": "auto",
            "allowed_scopes": "user",
            "trigger_memory_write_policy": "auto",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["memory_write_policy"] == "auto"
    assert body["allowed_scopes"] == "user"
    assert body["trigger_memory_write_policy"] == "auto"


@pytest.mark.asyncio
async def test_user_memory_settings_patch_rejects_explicit_null(
    client: AsyncClient,
) -> None:
    response = await client.patch(
        "/api/me/memory-settings",
        json={"memory_enabled": None},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_agent_memory_settings_default_and_patch(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent_id, _conversation_id = await _seed_agent(db)

    response = await client.get(f"/api/agents/{agent_id}/memory-settings")

    assert response.status_code == 200
    assert response.json() == {
        "memory_policy_override": "inherit",
        "memory_scopes_override": "inherit",
        "trigger_memory_policy_override": "inherit",
        "company_records_ceiling": "auto",
    }

    response = await client.patch(
        f"/api/agents/{agent_id}/memory-settings",
        json={
            "memory_policy_override": "auto",
            "memory_scopes_override": "agent_only",
            "trigger_memory_policy_override": "off",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["memory_policy_override"] == "auto"
    assert body["memory_scopes_override"] == "agent_only"
    assert body["trigger_memory_policy_override"] == "off"


@pytest.mark.asyncio
async def test_agent_memory_settings_patch_rejects_explicit_null(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent_id, _conversation_id = await _seed_agent(db)

    response = await client.patch(
        f"/api/agents/{agent_id}/memory-settings",
        json={"memory_policy_override": None},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_memory_record_crud_is_owner_scoped(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent_id, conversation_id = await _seed_agent(db)

    create_response = await client.post(
        "/api/memories",
        json={
            "scope": "agent",
            "agent_id": str(agent_id),
            "content": "This agent should summarize search results as a table first.",
            "reason": "The user configured the agent output style.",
            "source_conversation_id": str(conversation_id),
        },
    )

    assert create_response.status_code == 201
    memory = create_response.json()
    assert memory["scope"] == "agent"
    assert memory["agent_id"] == str(agent_id)
    assert memory["status"] == "active"

    list_response = await client.get(f"/api/memories?scope=agent&agent_id={agent_id}")
    assert list_response.status_code == 200
    assert [item["id"] for item in list_response.json()] == [memory["id"]]

    patch_response = await client.patch(
        f"/api/memories/{memory['id']}",
        json={"content": "This agent should lead reports with a concise table."},
    )
    assert patch_response.status_code == 200
    assert patch_response.json()["content"] == (
        "This agent should lead reports with a concise table."
    )

    delete_response = await client.delete(f"/api/memories/{memory['id']}")
    assert delete_response.status_code == 204

    list_response = await client.get(f"/api/memories?scope=agent&agent_id={agent_id}")
    assert list_response.status_code == 200
    assert list_response.json() == []


@pytest.mark.asyncio
async def test_memory_record_patch_rejects_explicit_null_content(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent_id, conversation_id = await _seed_agent(db)
    create_response = await client.post(
        "/api/memories",
        json={
            "scope": "agent",
            "agent_id": str(agent_id),
            "content": "This agent should summarize search results as a table first.",
            "source_conversation_id": str(conversation_id),
        },
    )
    assert create_response.status_code == 201
    memory = create_response.json()

    patch_response = await client.patch(
        f"/api/memories/{memory['id']}",
        json={"content": None},
    )

    assert patch_response.status_code == 422


@pytest.mark.asyncio
async def test_memory_proposal_approve_edit_and_reject(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent_id, conversation_id = await _seed_agent(db)

    proposal_response = await client.post(
        "/api/memory-proposals",
        json={
            "scope": "user",
            "content": "The user's preferred language is Korean.",
            "reason": "The user explicitly asked to remember it.",
            "agent_id": str(agent_id),
            "conversation_id": str(conversation_id),
            "source_run_id": "run-1",
        },
    )

    assert proposal_response.status_code == 201
    proposal = proposal_response.json()
    assert proposal["status"] == "pending"

    get_proposal_response = await client.get(f"/api/memory-proposals/{proposal['id']}")
    assert get_proposal_response.status_code == 200
    assert get_proposal_response.json()["id"] == proposal["id"]
    assert get_proposal_response.json()["status"] == "pending"

    approve_response = await client.post(
        f"/api/memory-proposals/{proposal['id']}/edit-and-approve",
        json={"content": "The user prefers concise Korean answers."},
    )
    assert approve_response.status_code == 200
    approved = approve_response.json()
    assert approved["proposal"]["status"] == "approved"
    assert approved["memory"]["content"] == "The user prefers concise Korean answers."

    get_approved_response = await client.get(f"/api/memory-proposals/{proposal['id']}")
    assert get_approved_response.status_code == 200
    assert get_approved_response.json()["status"] == "approved"
    assert get_approved_response.json()["content"] == ("The user prefers concise Korean answers.")

    reject_source = await client.post(
        "/api/memory-proposals",
        json={
            "scope": "agent",
            "content": "Use a verbose style.",
            "reason": "Rejected in the UI.",
            "agent_id": str(agent_id),
            "conversation_id": str(conversation_id),
        },
    )
    assert reject_source.status_code == 201

    reject_response = await client.post(
        f"/api/memory-proposals/{reject_source.json()['id']}/reject"
    )
    assert reject_response.status_code == 200
    assert reject_response.json()["status"] == "rejected"


@pytest.mark.asyncio
async def test_profile_routes_round_trip_and_refuse_over_budget(client: AsyncClient) -> None:
    empty = await client.get("/api/me/memory-profile")
    assert empty.status_code == 200
    assert empty.json()["user_profile"]["lines"] == [] and empty.json()["work_memo"] is None
    saved = await client.put(
        "/api/me/memory-profile/user_profile",
        json={"lines": [{"text": "존댓말로 답한다"}], "version": 0},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["version"] == 1 and body["budget_tokens"] == 800 and body["tokens"] > 0
    line = body["lines"][0]
    assert (line["origin"], line["readable"]) == ("user", True)
    stale = await client.put(
        "/api/me/memory-profile/user_profile", json={"lines": [], "version": 0}
    )
    assert stale.status_code == 422 and stale.json()["error"]["code"] == "MEMORY_PROFILE_CHANGED"
    too_long = await client.put(
        "/api/me/memory-profile/user_profile",
        json={"lines": [{"text": f"{i} " + "가" * 290} for i in range(3)]},
    )
    assert too_long.status_code == 422
    assert too_long.json()["error"]["code"] == "MEMORY_PROFILE_TOO_LONG"
    missing_agent = await client.put(
        "/api/me/memory-profile/work_memo", json={"lines": [{"text": "x"}]}
    )
    assert missing_agent.status_code == 422


@pytest.mark.asyncio
async def test_work_memo_needs_a_reachable_agent(client: AsyncClient, db: AsyncSession) -> None:
    agent_id, _ = await _seed_agent(db)
    saved = await client.put(
        "/api/me/memory-profile/work_memo",
        json={"agent_id": str(agent_id), "lines": [{"text": "표는 마크다운으로"}]},
    )
    assert saved.status_code == 200, saved.text
    both = await client.get(f"/api/me/memory-profile?agent_id={agent_id}")
    assert both.json()["work_memo"]["lines"][0]["text"] == "표는 마크다운으로"
    unknown = await client.get(f"/api/me/memory-profile?agent_id={uuid.uuid4()}")
    assert unknown.status_code == 404


@pytest.mark.asyncio
async def test_recall_preview_shows_what_would_go_in_and_records_nothing(
    client: AsyncClient, db: AsyncSession
) -> None:
    from sqlalchemy import func, select

    from app.models.memory import MemoryRecall, MemoryRecallRun

    created = await client.post(
        "/api/memories", json={"scope": "user", "content": "배포 전에는 세션 설정을 확인한다"}
    )
    assert created.status_code == 201
    preview = await client.post(
        "/api/me/memory-recall-preview", json={"message": "세션을 확인했나요?"}
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["mode"] == "fresh" and body["vector"] == "off" and body["analyzer"] == "suffix"
    assert [(i["id"], i["included"]) for i in body["items"]] == [(created.json()["id"], True)]
    assert 0 < body["tokens"] <= body["budget_tokens"] == 1500
    greeting = await client.post("/api/me/memory-recall-preview", json={"message": "안녕"})
    assert greeting.json()["mode"] == "skipped" and greeting.json()["items"] == []
    for model in (MemoryRecall, MemoryRecallRun):
        assert await db.scalar(select(func.count()).select_from(model)) == 0
