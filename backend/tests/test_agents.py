from __future__ import annotations

import uuid
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.conversation import Conversation
from app.models.model import Model
from app.models.tool import AgentToolLink, Tool
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TestSession


async def _create_model(client: AsyncClient) -> str:
    """Insert a default Model row directly — POST /api/models is gone in M5."""
    async with TestSession() as db:
        model = Model(
            provider="openai",
            model_name="gpt-4o",
            display_name="GPT-4o",
            is_default=True,
            context_window=128000,
        )
        db.add(model)
        await db.commit()
        await db.refresh(model)
        return str(model.id)


@pytest.mark.asyncio
async def test_agent_crud(client: AsyncClient):
    model_id = await _create_model(client)

    resp = await client.post(
        "/api/agents",
        json={
            "name": "Test Agent",
            "description": "A test agent",
            "system_prompt": "You are a helpful assistant.",
            "model_id": model_id,
        },
    )
    assert resp.status_code == 201
    agent = resp.json()
    assert agent["name"] == "Test Agent"
    assert agent["model"]["display_name"] == "GPT-4o"
    assert agent["model"]["context_window"] == 128000
    assert agent["identity_mode"] == "per_user"
    assert agent["runtime_name"].startswith("agent_")
    agent_id = agent["id"]

    resp = await client.get("/api/agents")
    assert resp.status_code == 200
    assert len(resp.json()) == 1

    resp = await client.get(f"/api/agents/{agent_id}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "Test Agent"

    resp = await client.put(
        f"/api/agents/{agent_id}",
        json={"name": "Updated Agent"},
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Updated Agent"

    resp = await client.delete(f"/api/agents/{agent_id}")
    assert resp.status_code == 204

    resp = await client.get("/api/agents")
    assert len(resp.json()) == 0


@pytest.mark.asyncio
async def test_create_agent_accepts_fixed_identity(client: AsyncClient) -> None:
    model_id = await _create_model(client)

    resp = await client.post(
        "/api/agents",
        json={
            "name": "Automation Agent",
            "description": "runs on schedule",
            "system_prompt": "prompt",
            "model_id": model_id,
            "identity_mode": "fixed",
        },
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["identity_mode"] == "fixed"
    assert body["runtime_name"].startswith("agent_")


@pytest.mark.asyncio
async def test_update_agent_rejects_per_user_when_active_trigger_exists(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    model_id = await _create_model(client)
    resp = await client.post(
        "/api/agents",
        json={
            "name": "Scheduled Agent",
            "description": "test",
            "system_prompt": "prompt",
            "model_id": model_id,
            "identity_mode": "fixed",
        },
    )
    assert resp.status_code == 201
    agent_id = resp.json()["id"]
    db.add(
        AgentTrigger(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_id=uuid.UUID(agent_id),
            user_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
            name="active schedule",
            trigger_type="interval",
            schedule_config={"interval_minutes": 10},
            input_message="run",
            status="active",
        )
    )
    await db.commit()

    update = await client.put(
        f"/api/agents/{agent_id}",
        json={"identity_mode": "per_user"},
    )

    assert update.status_code == 422
    assert "active triggers" in update.text


@pytest.mark.asyncio
async def test_list_agent_summaries_returns_lean_card_payload(client: AsyncClient):
    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)

    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.is_favorite = True
        agent.model_fallback_list = [model_id]
        tool = Tool(
            user_id=agent.user_id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            name="Web Search",
            definition_key="builtin:web_search",
            description="Search the web",
        )
        db.add(tool)
        await db.flush()
        db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
        db.add(
            Conversation(
                agent_id=agent.id,
                title="Recent",
                unread_count=3,
                user_id=agent.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                agent_name_snapshot=agent.name,
                last_activity_at=datetime.now(UTC),
            )
        )
        await db.commit()

    resp = await client.get("/api/agents/summary")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    summary = data[0]
    assert summary == {
        "id": agent_id,
        "name": "Opener Agent",
        "description": "test",
        "status": "active",
        "is_favorite": True,
        "image_url": None,
        "model_display_name": "GPT-4o",
        "tool_count": 1,
        "fallback_count": 1,
        "created_at": summary["created_at"],
        "updated_at": summary["updated_at"],
        "last_used_at": summary["last_used_at"],
        "unread_count": 3,
    }
    assert summary["last_used_at"] is not None
    assert "system_prompt" not in summary
    assert "tools" not in summary


@pytest.mark.asyncio
async def test_get_nonexistent_agent(client: AsyncClient):
    resp = await client.get("/api/agents/00000000-0000-0000-0000-000000000099")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_update_nonexistent_agent(client: AsyncClient):
    resp = await client.put(
        "/api/agents/00000000-0000-0000-0000-000000000099",
        json={"name": "Updated"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_toggle_favorite(client: AsyncClient):
    model_id = await _create_model(client)
    resp = await client.post(
        "/api/agents",
        json={
            "name": "Fav Agent",
            "description": "test",
            "system_prompt": "prompt",
            "model_id": model_id,
        },
    )
    agent_id = resp.json()["id"]
    assert resp.json()["is_favorite"] is False

    resp = await client.patch(f"/api/agents/{agent_id}/favorite")
    assert resp.status_code == 200
    assert resp.json()["is_favorite"] is True

    resp = await client.patch(f"/api/agents/{agent_id}/favorite")
    assert resp.status_code == 200
    assert resp.json()["is_favorite"] is False


@pytest.mark.asyncio
async def test_toggle_favorite_nonexistent(client: AsyncClient):
    resp = await client.patch("/api/agents/00000000-0000-0000-0000-000000000099/favorite")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_nonexistent_agent(client: AsyncClient):
    resp = await client.delete("/api/agents/00000000-0000-0000-0000-000000000099")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_agent_image_preview_serves_cached_webp(client: AsyncClient, tmp_path):
    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)

    source = tmp_path / "agent.png"
    image = Image.new("RGB", (1024, 640), color=(28, 148, 108))
    image.save(source)

    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.image_path = str(source)
        await db.commit()

    preview_resp = await client.get(f"/api/agents/{agent_id}/image?variant=preview")

    assert preview_resp.status_code == 200
    assert preview_resp.headers["content-type"] == "image/webp"
    preview = Image.open(BytesIO(preview_resp.content))
    assert preview.format == "WEBP"
    assert max(preview.size) == 768

    original_resp = await client.get(f"/api/agents/{agent_id}/image")
    assert original_resp.status_code == 200
    assert original_resp.headers["content-type"] == "image/png"
    assert original_resp.content == source.read_bytes()


@pytest.mark.asyncio
async def test_agent_image_route_keeps_missing_path_reference(client: AsyncClient):
    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)
    stored_path = f"data/agents/{agent_id}/avatar.png"

    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.image_path = stored_path
        await db.commit()

    resp = await client.get(f"/api/agents/{agent_id}/image")

    assert resp.status_code == 204
    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        assert agent.image_path == stored_path


@pytest.mark.asyncio
async def test_agent_image_route_serves_legacy_data_path_from_data_root(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    data_root = tmp_path / "data"
    monkeypatch.setattr(settings, "data_root", str(data_root))
    monkeypatch.setattr(settings, "agent_image_dir", str(data_root / "agents"))

    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)
    source = data_root / "agents" / agent_id / "avatar.png"
    source.parent.mkdir(parents=True)
    image = Image.new("RGB", (64, 64), color=(28, 148, 108))
    image.save(source)

    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.image_path = f"data/agents/{agent_id}/avatar.png"
        await db.commit()

    resp = await client.get(f"/api/agents/{agent_id}/image")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == source.read_bytes()


@pytest.mark.asyncio
async def test_agent_summary_recovers_avatar_file_when_db_path_is_null(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path / "agents"))

    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)
    source = tmp_path / "agents" / agent_id / "avatar.png"
    source.parent.mkdir(parents=True)
    image = Image.new("RGB", (64, 64), color=(28, 148, 108))
    image.save(source)

    resp = await client.get("/api/agents/summary")

    assert resp.status_code == 200
    [summary] = resp.json()
    assert summary["image_url"].startswith(f"/api/agents/{agent_id}/image?t=")


def test_builder_sessions_agent_id_fk_set_null():
    """Builder session FK 가 ``ON DELETE SET NULL`` 이어야 PostgreSQL 에서 agent
    삭제 시 세션이 cascade-delete 되거나 ForeignKeyViolation 으로 막히지 않는다.

    Test runner 의 SQLite 는 기본 FK 비활성화라 runtime fire 검증 불가 →
    SQLAlchemy metadata 의 FK 정의 자체를 검증해 PostgreSQL 동작을 보장.
    """
    from app.models.builder_session import BuilderSession

    fk = next(c for c in BuilderSession.__table__.foreign_keys if c.column.table.name == "agents")
    assert fk.ondelete == "SET NULL"


async def _create_agent(client: AsyncClient, model_id: str) -> str:
    resp = await client.post(
        "/api/agents",
        json={
            "name": "Opener Agent",
            "description": "test",
            "system_prompt": "prompt",
            "model_id": model_id,
        },
    )
    assert resp.status_code == 201
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_opener_questions_create_and_update(client: AsyncClient):
    """Create + PUT update with opener_questions; round-trip via GET."""
    model_id = await _create_model(client)

    resp = await client.post(
        "/api/agents",
        json={
            "name": "Opener Agent",
            "description": "test",
            "system_prompt": "prompt",
            "model_id": model_id,
            "opener_questions": ["오늘 날씨?", "오늘 며칠?"],
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["opener_questions"] == ["오늘 날씨?", "오늘 며칠?"]
    agent_id = body["id"]

    resp = await client.put(
        f"/api/agents/{agent_id}",
        json={"opener_questions": ["새 질문 1", "새 질문 2", "새 질문 3"]},
    )
    assert resp.status_code == 200
    assert resp.json()["opener_questions"] == ["새 질문 1", "새 질문 2", "새 질문 3"]

    resp = await client.get(f"/api/agents/{agent_id}")
    assert resp.status_code == 200
    assert resp.json()["opener_questions"] == ["새 질문 1", "새 질문 2", "새 질문 3"]

    resp = await client.put(
        f"/api/agents/{agent_id}",
        json={"opener_questions": []},
    )
    assert resp.status_code == 200
    assert resp.json()["opener_questions"] == []


@pytest.mark.asyncio
async def test_opener_questions_validation_too_many(client: AsyncClient):
    """13 items → 422."""
    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)

    resp = await client.put(
        f"/api/agents/{agent_id}",
        json={"opener_questions": [f"질문 {i}" for i in range(13)]},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_opener_questions_validation_empty_item(client: AsyncClient):
    """Whitespace-only entry → 422."""
    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)

    resp = await client.put(
        f"/api/agents/{agent_id}",
        json={"opener_questions": ["좋은 질문", "   "]},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_opener_questions_validation_too_long(client: AsyncClient):
    """201-char item → 422."""
    model_id = await _create_model(client)
    agent_id = await _create_agent(client, model_id)

    resp = await client.put(
        f"/api/agents/{agent_id}",
        json={"opener_questions": ["a" * 201]},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_list_middlewares(client: AsyncClient):
    resp = await client.get("/api/middlewares")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) > 0
    types = {item["type"] for item in data}
    assert "summarization" not in types
    assert "tool_retry" in types
    assert "human_in_the_loop" in types


async def _create_named_agent(client: AsyncClient, model_id: str, name: str) -> str:
    resp = await client.post(
        "/api/agents",
        json={
            "name": name,
            "description": f"{name} desc",
            "system_prompt": "prompt",
            "model_id": model_id,
        },
    )
    assert resp.status_code == 201
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_create_with_sub_agents(client: AsyncClient):
    """Create parent agent with sub_agent_ids → response.sub_agents populated."""
    model_id = await _create_model(client)
    sub_id = await _create_named_agent(client, model_id, "Sub Agent")

    resp = await client.post(
        "/api/agents",
        json={
            "name": "Parent Agent",
            "description": "owns sub agents",
            "system_prompt": "prompt",
            "model_id": model_id,
            "sub_agent_ids": [sub_id],
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert len(body["sub_agents"]) == 1
    assert body["sub_agents"][0]["id"] == sub_id
    assert body["sub_agents"][0]["name"] == "Sub Agent"


@pytest.mark.asyncio
async def test_update_sub_agents_replace(client: AsyncClient):
    """PUT replaces existing sub_agent_links wholesale."""
    model_id = await _create_model(client)
    sub_a = await _create_named_agent(client, model_id, "Sub A")
    sub_b = await _create_named_agent(client, model_id, "Sub B")
    sub_c = await _create_named_agent(client, model_id, "Sub C")

    resp = await client.post(
        "/api/agents",
        json={
            "name": "Parent",
            "description": "test",
            "system_prompt": "prompt",
            "model_id": model_id,
            "sub_agent_ids": [sub_a],
        },
    )
    parent_id = resp.json()["id"]
    assert [s["id"] for s in resp.json()["sub_agents"]] == [sub_a]

    resp = await client.put(
        f"/api/agents/{parent_id}",
        json={"sub_agent_ids": [sub_b, sub_c]},
    )
    assert resp.status_code == 200
    sub_ids = [s["id"] for s in resp.json()["sub_agents"]]
    assert sub_ids == [sub_b, sub_c]

    resp = await client.put(
        f"/api/agents/{parent_id}",
        json={"sub_agent_ids": []},
    )
    assert resp.status_code == 200
    assert resp.json()["sub_agents"] == []


@pytest.mark.asyncio
async def test_sub_agent_self_reference_reject(client: AsyncClient):
    """PUT /agents/{A} with sub_agent_ids=[A.id] → 400."""
    model_id = await _create_model(client)
    agent_id = await _create_named_agent(client, model_id, "Self")

    resp = await client.put(
        f"/api/agents/{agent_id}",
        json={"sub_agent_ids": [agent_id]},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_sub_agent_duplicate_ids_reject(client: AsyncClient):
    """sub_agent_ids 중복은 schema validator에서 422."""
    model_id = await _create_model(client)
    sub_id = await _create_named_agent(client, model_id, "Sub")

    resp = await client.post(
        "/api/agents",
        json={
            "name": "Parent",
            "description": "test",
            "system_prompt": "prompt",
            "model_id": model_id,
            "sub_agent_ids": [sub_id, sub_id],
        },
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_sub_agent_cascade_delete(client: AsyncClient):
    """Parent 삭제 시 agent_subagents 행도 사라진다."""
    from sqlalchemy import select

    from app.models.agent_subagent import AgentSubAgentLink
    from tests.conftest import TestSession

    model_id = await _create_model(client)
    sub_id = await _create_named_agent(client, model_id, "Sub")
    resp = await client.post(
        "/api/agents",
        json={
            "name": "Parent",
            "description": "test",
            "system_prompt": "prompt",
            "model_id": model_id,
            "sub_agent_ids": [sub_id],
        },
    )
    parent_id = resp.json()["id"]

    async with TestSession() as session:
        result = await session.execute(select(AgentSubAgentLink))
        links = result.scalars().all()
        assert len(links) == 1

    resp = await client.delete(f"/api/agents/{parent_id}")
    assert resp.status_code == 204

    async with TestSession() as session:
        result = await session.execute(select(AgentSubAgentLink))
        links = result.scalars().all()
        assert len(links) == 0


@pytest.mark.asyncio
async def test_sub_agent_mix_self_and_valid_reject(client: AsyncClient):
    """sub_agent_ids에 자기 자신 + 유효한 sub_id가 섞여 있어도 400으로 reject."""
    model_id = await _create_model(client)
    valid_sub_id = await _create_named_agent(client, model_id, "ValidSub")
    parent_id = await _create_named_agent(client, model_id, "Parent")

    resp = await client.put(
        f"/api/agents/{parent_id}",
        json={"sub_agent_ids": [valid_sub_id, parent_id]},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_sub_agent_nonexistent_id_rejected(client: AsyncClient):
    """존재하지 않는 sub_agent_id → 400 (DB FK 위반으로 500 안 됨)."""
    import uuid as _uuid

    model_id = await _create_model(client)
    parent_id = await _create_named_agent(client, model_id, "Parent")

    fake = str(_uuid.uuid4())
    resp = await client.put(
        f"/api/agents/{parent_id}",
        json={"sub_agent_ids": [fake]},
    )
    assert resp.status_code == 400
    assert "Invalid or unauthorized" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_tool_ids_nonexistent_rejected(client: AsyncClient):
    """존재하지 않는 tool_id → 400 (FK 위반 500 방지)."""
    import uuid as _uuid

    model_id = await _create_model(client)
    parent_id = await _create_named_agent(client, model_id, "Parent")

    fake = str(_uuid.uuid4())
    resp = await client.put(f"/api/agents/{parent_id}", json={"tool_ids": [fake]})
    assert resp.status_code == 400
    assert "tool_ids" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_skill_ids_nonexistent_rejected(client: AsyncClient):
    """존재하지 않는 skill_id → 400."""
    import uuid as _uuid

    model_id = await _create_model(client)
    parent_id = await _create_named_agent(client, model_id, "Parent")

    fake = str(_uuid.uuid4())
    resp = await client.put(f"/api/agents/{parent_id}", json={"skill_ids": [fake]})
    assert resp.status_code == 400
    assert "skill_ids" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_sub_agent_cross_user_owner_rejected(client: AsyncClient):
    """타 사용자가 소유한 agent를 sub_agent로 묶으려 하면 400.

    PoC라 default user가 1명이지만, 다른 user_id로 직접 INSERT한 agent를
    request로 보내면 service의 user_id 필터에 걸려 reject되어야 한다.
    """
    import uuid as _uuid

    from app.models.agent import Agent
    from tests.conftest import TestSession

    model_id = await _create_model(client)
    parent_id = await _create_named_agent(client, model_id, "Parent")

    foreign_user_id = _uuid.uuid4()
    foreign_agent_id = _uuid.uuid4()
    async with TestSession() as session:
        session.add(
            Agent(
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                id=foreign_agent_id,
                user_id=foreign_user_id,
                name="ForeignAgent",
                description="taint",
                system_prompt="x",
                model_id=_uuid.UUID(model_id),
            )
        )
        await session.commit()

    resp = await client.put(
        f"/api/agents/{parent_id}",
        json={"sub_agent_ids": [str(foreign_agent_id)]},
    )
    assert resp.status_code == 400
    assert "Invalid or unauthorized" in resp.json()["error"]["message"]


OUTFIT = {
    "tint": "#197da4",
    "shape": "chubby",
    "top": "antenna",
    "head": "mailcap",
    "face": "monocle",
    "neck": "bell",
    "hand": "leaf-coaster",
}


async def _avatar_agent(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[str, Path]:
    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path / "agents"))
    model_id = await _create_model(client)
    created = await client.post(
        "/api/agents",
        json={"name": "Avatar", "system_prompt": "p", "model_id": model_id},
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]
    return agent_id, tmp_path / "agents" / agent_id


async def _appearance(client: AsyncClient, agent_id: str) -> dict:
    response = await client.get(f"/api/agents/{agent_id}/appearance")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


async def _stored(agent_id: str) -> Agent:
    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        return agent


def _renders(folder: Path) -> list[Path]:
    return sorted(folder.glob("render-*.png")) if folder.is_dir() else []


def _upload_temps(folder: Path) -> list[Path]:
    return sorted(folder.glob(".upload-*.tmp")) if folder.is_dir() else []


@pytest.mark.asyncio
async def test_avatar_upload_replaces_the_image_and_reports_both_versions(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from app.services.tenants.versioning import etag
    from tests.agent_avatar_support import png_bytes, upload_image

    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    before = (await client.get(f"/api/agents/{agent_id}")).json()
    first = await _appearance(client, agent_id)
    assert first["version"] == 0 and first["can_edit"] is True
    saved = await client.put(
        f"/api/agents/{agent_id}/appearance", json={"expected_version": 0, "appearance": OUTFIT}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json() == {**first, "version": 1, "appearance": OUTFIT}
    assert (await client.get(f"/api/agents/{agent_id}")).json()["updated_at"] == before[
        "updated_at"
    ]

    uploaded = await upload_image(client, agent_id, first["image_etag"], 1)
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    stored = await _stored(agent_id)
    assert body["image_source"] == "3d"
    assert body["image_appearance_version"] == 1 and body["image_capture_version"] == 1
    assert body["previous_image_etag"] == first["image_etag"]
    assert body["image_etag"] == etag(stored.updated_at)
    assert body["previous_updated_at"] == before["updated_at"]
    assert (await _appearance(client, agent_id))["image_etag"] == body["image_etag"]
    renders = _renders(folder)
    assert [Path(stored.image_path or "")] == renders
    assert stored.previous_image_path is None
    with Image.open(renders[0]) as image, Image.open(BytesIO(png_bytes())) as sent:
        assert image.mode == "RGB" and image.tobytes() == sent.convert("RGB").tobytes()
        assert not {key for key in image.info if key not in ("dpi",)}

    detail = (await client.get(f"/api/agents/{agent_id}")).json()
    listed = (await client.get("/api/agents")).json()
    summary = (await client.get("/api/agents/summary")).json()
    assert detail["image_url"] == body["image_url"]
    assert [item["image_url"] for item in listed] == [body["image_url"]]
    assert [item["image_url"] for item in summary] == [body["image_url"]]
    assert detail["image_source"] == "3d" and detail["image_capture_version"] == 1
    served = await client.get(f"/api/agents/{agent_id}/image")
    assert served.status_code == 200 and served.content == renders[0].read_bytes()

    replay = await upload_image(client, agent_id, first["image_etag"], 1)
    assert replay.status_code == 409, replay.text
    assert _renders(folder) == renders
    assert _upload_temps(folder) == []
    assert (await client.get(f"/api/agents/{agent_id}")).json()["image_url"] == body["image_url"]

    second = await upload_image(client, agent_id, body["image_etag"], 1)
    assert second.status_code == 200, second.text
    again = await _stored(agent_id)
    assert again.previous_image_path == stored.image_path
    assert len(_renders(folder)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "status", "code"),
    [
        ("jpeg", 422, "AVATAR_IMAGE_INVALID"),
        ("small", 422, "AVATAR_IMAGE_INVALID"),
        ("translucent", 422, "AVATAR_IMAGE_INVALID"),
        ("color_key", 422, "AVATAR_IMAGE_INVALID"),
        ("palette", 422, "AVATAR_IMAGE_INVALID"),
        ("deep", 422, "AVATAR_IMAGE_INVALID"),
        ("deep_rgb", 422, "AVATAR_IMAGE_INVALID"),
        ("large", 413, "AVATAR_TOO_LARGE"),
        ("no_if_match", 409, "stale_version"),
        ("wrong_if_match", 409, "stale_version"),
        ("appearance_version", 409, "OFFICE_APPEARANCE_CONFLICT"),
        ("future_capture", 422, "CAPTURE_VERSION_UNSUPPORTED"),
    ],
)
async def test_avatar_upload_rejections_leave_the_agent_untouched(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
    status: int,
    code: str,
):
    from app.schemas.office_appearance_catalog import CAPTURE_VERSION
    from tests.agent_avatar_support import deep_rgb_png, png_bytes, upload_image

    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    first = await _appearance(client, agent_id)
    before = (await client.get(f"/api/agents/{agent_id}")).json()
    jpeg = BytesIO()
    Image.new("RGB", (512, 512)).save(jpeg, format="JPEG")
    bodies = {
        "jpeg": jpeg.getvalue(),
        "small": png_bytes((256, 256)),
        "translucent": png_bytes(mode="RGBA", color=(1, 2, 3, 254)),
        "color_key": png_bytes(transparency=(244, 237, 227)),
        "palette": png_bytes(mode="P", color=3),
        "deep": png_bytes(mode="I;16", color=300),
        "deep_rgb": deep_rgb_png(),
        "large": png_bytes() + b"\0" * (2 * 1024 * 1024),
    }
    etag = {"no_if_match": None, "wrong_if_match": '"2001-01-01T00:00:00+00:00"'}.get(
        case, first["image_etag"]
    )
    response = await upload_image(
        client,
        agent_id,
        etag,
        5 if case == "appearance_version" else 0,
        body=bodies.get(case),
        capture_version=CAPTURE_VERSION + 1 if case == "future_capture" else 1,
    )
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    after = (await client.get(f"/api/agents/{agent_id}")).json()
    assert after["updated_at"] == before["updated_at"] and after["image_url"] is None
    stored = await _stored(agent_id)
    assert stored.image_path is None and stored.image_source is None
    assert _renders(folder) == []
    assert _upload_temps(folder) == []


@pytest.mark.asyncio
async def test_avatar_upload_rejects_an_older_capture_spec_for_the_same_outfit(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from app.services import agent_avatar_upload
    from tests.agent_avatar_support import upload_image

    monkeypatch.setattr(agent_avatar_upload, "CAPTURE_VERSION", 2)
    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    first = await _appearance(client, agent_id)
    newer = await upload_image(client, agent_id, first["image_etag"], 0, capture_version=2)
    assert newer.status_code == 200, newer.text
    late = await upload_image(client, agent_id, newer.json()["image_etag"], 0, capture_version=1)
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "CAPTURE_VERSION_STALE"
    assert (await _stored(agent_id)).image_capture_version == 2
    assert len(_renders(folder)) == 1
    assert _upload_temps(folder) == []


class _FakeImageResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeImageClient:
    def __init__(self, *args: object, **kwargs: object) -> None:
        return None

    async def __aenter__(self) -> _FakeImageClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def post(self, *args: object, **kwargs: object) -> _FakeImageResponse:
        import base64

        from tests.agent_avatar_support import png_bytes

        encoded = base64.b64encode(png_bytes((64, 64), (200, 30, 30))).decode()
        content = f"data:image/png;base64,{encoded}"
        return _FakeImageResponse({"choices": [{"message": {"content": content}}]})


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["generated_row", "legacy_avatar_file", "generate_post"])
async def test_generated_and_unlabelled_images_are_kept_until_the_switch_is_confirmed(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin: str
):
    from types import SimpleNamespace

    from app.services import image_service
    from tests.agent_avatar_support import png_bytes, upload_image

    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    folder.mkdir(parents=True)
    legacy = folder / "avatar.png"
    legacy.write_bytes(png_bytes((64, 64), (30, 30, 200)))
    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.image_appearance_version, agent.image_capture_version = 4, 1
        if origin == "generated_row":
            agent.image_path, agent.image_source = str(legacy), "generated"
        await db.commit()
    if origin == "generate_post":

        async def configured(_db: object, _role: str) -> SimpleNamespace:
            return SimpleNamespace(api_key="k", model_name="m", base_url="http://image.test")

        monkeypatch.setattr(image_service, "resolve_system_model", configured)
        monkeypatch.setattr(image_service, "_load_reference_image_base64", lambda: "")
        monkeypatch.setattr(image_service.httpx, "AsyncClient", _FakeImageClient)
        generated = await client.post(f"/api/agents/{agent_id}/image")
        assert generated.status_code == 200, generated.text
    stored = await _stored(agent_id)
    if origin == "generate_post":
        assert stored.image_source == "generated"
        assert stored.image_appearance_version is None and stored.image_capture_version is None
    shown = (await client.get(f"/api/agents/{agent_id}")).json()["image_url"]
    assert shown is not None
    kept_bytes = (await client.get(f"/api/agents/{agent_id}/image")).content

    confirmed = await _appearance(client, agent_id)
    for replace in (None, False):
        kept = await upload_image(
            client, agent_id, confirmed["image_etag"], 0, replace_generated=replace
        )
        assert kept.status_code == 409, kept.text
        assert kept.json()["error"]["code"] == "GENERATED_IMAGE_KEPT"
    assert (await client.get(f"/api/agents/{agent_id}")).json()["image_url"] == shown
    assert (await client.get(f"/api/agents/{agent_id}/image")).content == kept_bytes
    assert _renders(folder) == []
    assert _upload_temps(folder) == []

    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.name = "Renamed"
        await db.commit()
    stale = await upload_image(client, agent_id, confirmed["image_etag"], 0, replace_generated=True)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    assert _upload_temps(folder) == []
    current = await _appearance(client, agent_id)
    switched = await upload_image(
        client, agent_id, current["image_etag"], 0, replace_generated=True
    )
    assert switched.status_code == 200, switched.text
    assert (await _stored(agent_id)).image_source == "3d"
    assert legacy.is_file()


@pytest.mark.asyncio
async def test_avatar_upload_failure_before_and_after_commit_shows_one_consistent_image(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from app.services import agent_avatar_upload
    from tests.agent_avatar_support import upload_image

    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    first = await upload_image(
        client, agent_id, (await _appearance(client, agent_id))["image_etag"], 0
    )
    assert first.status_code == 200, first.text
    original = (await _stored(agent_id)).image_path
    real_move = agent_avatar_upload._move

    def written_then_failed(source: Path, target: Path) -> None:
        real_move(source, target)
        raise RuntimeError("injected after the file write")

    monkeypatch.setattr(agent_avatar_upload, "_move", written_then_failed)
    with pytest.raises(RuntimeError, match="after the file write"):
        await upload_image(client, agent_id, first.json()["image_etag"], 0)
    assert (await _stored(agent_id)).image_path == original
    detail = (await client.get(f"/api/agents/{agent_id}")).json()
    assert detail["image_url"] == first.json()["image_url"]
    served = await client.get(f"/api/agents/{agent_id}/image")
    assert served.content == _bytes(original)
    assert len(_renders(folder)) == 2

    monkeypatch.setattr(agent_avatar_upload, "_move", real_move)

    def committed_then_failed(*args: object, **kwargs: object) -> str:
        raise RuntimeError("injected after the commit")

    monkeypatch.setattr(agent_avatar_upload, "build_agent_image_url", committed_then_failed)
    with pytest.raises(RuntimeError, match="after the commit"):
        await upload_image(client, agent_id, first.json()["image_etag"], 0)
    stored = await _stored(agent_id)
    assert stored.image_path != original and stored.previous_image_path == original
    detail = (await client.get(f"/api/agents/{agent_id}")).json()
    assert detail["image_url"] != first.json()["image_url"]
    served = await client.get(f"/api/agents/{agent_id}/image")
    assert served.content == _bytes(stored.image_path)


@pytest.mark.asyncio
async def test_two_uploads_in_the_same_second_get_different_image_urls(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from app.services.tenants import versioning
    from tests.agent_avatar_support import upload_image

    agent_id, _folder = await _avatar_agent(client, monkeypatch, tmp_path)
    frozen = datetime(2030, 1, 1, 12, 0, 0, tzinfo=UTC)

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return frozen

    monkeypatch.setattr(versioning, "datetime", FrozenClock)
    etag = (await _appearance(client, agent_id))["image_etag"]
    urls = []
    for _ in range(2):
        response = await upload_image(client, agent_id, etag, 0)
        assert response.status_code == 200, response.text
        urls.append(response.json()["image_url"])
        etag = response.json()["image_etag"]
    assert urls[0] != urls[1]
    assert (await client.get(f"/api/agents/{agent_id}")).json()["image_url"] == urls[1]


@pytest.mark.asyncio
async def test_avatar_upload_rechecks_edit_rights_after_the_file_is_validated(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from app.exceptions import ForbiddenError
    from app.services import agent_access_views, agent_avatar_upload
    from tests.agent_avatar_support import upload_image

    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    etag = (await _appearance(client, agent_id))["image_etag"]
    before = (await client.get(f"/api/agents/{agent_id}")).json()
    real = agent_access_views.authorized_agent
    real_validate = agent_avatar_upload.validated_png
    calls: list[str] = []

    async def validated(file: object) -> bytes:
        calls.append("validated")
        return await real_validate(file)  # type: ignore[arg-type]

    async def first_call_only(*args: object, **kwargs: object) -> Agent:
        calls.append(str(args[4]))
        if calls.count("can_edit") > 1:
            raise ForbiddenError("AGENT_FORBIDDEN", "edit rights were revoked")
        return await real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(agent_access_views, "authorized_agent", first_call_only)
    monkeypatch.setattr(agent_avatar_upload, "validated_png", validated)
    response = await upload_image(client, agent_id, etag, 0)
    assert response.status_code == 403, response.text
    assert calls == ["can_edit", "validated", "can_edit"]
    stored = await _stored(agent_id)
    assert stored.image_path is None and stored.image_source is None
    after = (await client.get(f"/api/agents/{agent_id}")).json()
    assert after["updated_at"] == before["updated_at"]
    assert not folder.exists() or not any(folder.rglob("*"))


@pytest.mark.asyncio
async def test_disabled_avatar_upload_returns_503_without_touching_the_agent(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from tests.agent_avatar_support import upload_image

    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    etag = (await _appearance(client, agent_id))["image_etag"]
    monkeypatch.setattr(settings, "agent_avatar_upload_enabled", False)
    response = await upload_image(client, agent_id, etag, 0)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "AVATAR_UPLOAD_DISABLED"
    assert (await _stored(agent_id)).image_path is None and _renders(folder) == []


@pytest.mark.asyncio
async def test_3d_rows_never_fall_back_to_an_old_avatar_file(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from tests.agent_avatar_support import png_bytes

    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    folder.mkdir(parents=True)
    (folder / "avatar.png").write_bytes(png_bytes((64, 64)))
    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        agent.image_path = str(folder / f"render-{uuid.uuid4()}.png")
        agent.image_source = "3d"
        await db.commit()
    assert (await client.get(f"/api/agents/{agent_id}")).json()["image_url"] is None
    assert [item["image_url"] for item in (await client.get("/api/agents/summary")).json()] == [
        None
    ]
    assert (await client.get(f"/api/agents/{agent_id}/image")).status_code == 204


def _bytes(path: str | None) -> bytes:
    return Path(path or "").read_bytes()


@pytest.mark.asyncio
async def test_company_export_carries_only_the_images_the_agent_row_points_at(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from app.services.platform.tenant_files import company_files, export_entries
    from tests.agent_avatar_support import png_bytes, upload_image

    monkeypatch.setattr(settings, "data_root", str(tmp_path / "data"))
    agent_id, folder = await _avatar_agent(client, monkeypatch, tmp_path)
    etag = (await _appearance(client, agent_id))["image_etag"]
    for _ in range(2):
        response = await upload_image(client, agent_id, etag, 0)
        assert response.status_code == 200, response.text
        etag = response.json()["image_etag"]
    stored = await _stored(agent_id)
    stray = folder / f"render-{uuid.uuid4()}.png"
    stray.write_bytes(png_bytes())
    (folder / "avatar.png").write_bytes(png_bytes((64, 64)))
    (folder / ".previews").mkdir()
    (folder / ".previews" / "agent-x.webp").write_bytes(b"preview")
    (folder / "notes.txt").write_text("kept")
    async with TestSession() as db:
        files = await company_files(db, TEST_TENANT_ID)
    exported = {path.name for _name, path in export_entries(files)}
    assert Path(stored.image_path or "").name in exported
    assert Path(stored.previous_image_path or "").name in exported
    assert "notes.txt" in exported
    assert not {stray.name, "avatar.png", "agent-x.webp"} & exported
