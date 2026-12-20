from datetime import UTC, datetime
from uuid import UUID

import numpy as np
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job
from app.models.memory import MemoryEmbedding, MemoryRecord, UserMemorySettings
from app.services import (
    memory_embedder,
    memory_index,
    memory_lifecycle,
    memory_recall,
    memory_service,
)
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_memory_index_identity import _job, _record, _row, _selected_model

pytestmark = pytest.mark.asyncio
MARKER = "다람쥐 관찰 일정은 다음 주 화요일입니다"


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []

    async def nori(text: str, *, timeout_ms: int) -> tuple[str, ...]:
        events.append("nori:" + text)
        return ("다람쥐", "관찰", "일정")

    async def embed(_self: object, texts: list[str], *, seconds: float) -> list[np.ndarray]:
        events.extend("embed:" + t for t in texts)
        return [memory_embedder.normalized([0, 1, 0]) for _ in texts]

    monkeypatch.setattr(memory_index.settings, "opensearch_url", "http://nori.test")
    monkeypatch.setattr(memory_index.korean_terms, "nori_terms", nori)
    monkeypatch.setattr(memory_embedder.OpenAIShapedEmbedder, "embed", embed)
    return events


async def _clean(db: AsyncSession) -> None:
    assert (
        await memory_lifecycle.purge_expired(
            db,
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            experience_days=None,
            now=datetime.now(UTC).replace(tzinfo=None),
        )
        == 0
    )


async def _unindexed(db: AsyncSession, record: MemoryRecord) -> None:
    await db.refresh(record)
    assert record.search_tokens is None and record.search_tokens_analyzer is None
    assert (
        await db.scalar(select(MemoryEmbedding).where(MemoryEmbedding.record_id == record.id))
        is None
    )
    assert record.content == MARKER and record.status == "active"


@pytest.mark.parametrize(
    "setting", [{"memory_enabled": False}, {"memory_read_enabled": False}, {"approval_mode": "off"}]
)
async def test_disabled_owner_cleanup_and_rebuild(
    db: AsyncSession, calls: list[str], setting: dict
) -> None:
    _, model = await _selected_model(db)
    ctx = unit_context(TEST_USER_ID)
    record = _record(db, TEST_TENANT_ID, TEST_ORG_ID, MARKER)
    record.search_tokens, record.search_tokens_analyzer = "다람쥐", "legacy"
    pref = UserMemorySettings(user_id=TEST_USER_ID, **setting)
    db.add(pref)
    await db.flush()
    db.add(_row(record, "old"))
    await db.commit()
    previous = record.updated_at
    await _clean(db)
    await _clean(db)
    await _unindexed(db, record)
    assert previous == record.updated_at
    assert not (await memory_service.resolve_effective_policy(db, context=ctx)).read_enabled
    filters = memory_recall.Filters("user", None)
    assert (
        await memory_recall.preview(db, ctx, messages=[MARKER], filters=filters)
    ).mode == "skipped"
    assert not await memory_recall.search(db, ctx, queries=[MARKER], filters=filters)
    empty = {"retokenized": 0, "embedded": 0}
    assert await memory_index.index_records(db, [record], model) == empty
    assert await memory_index._run(_job({"all": True})) == empty
    assert await memory_index._run(_job({"record_ids": [str(record.id)]})) == empty
    assert not calls
    await _unindexed(db, record)
    pref.approval_mode = "read_only"
    pref.memory_enabled = pref.memory_read_enabled = True
    await db.commit()
    assert await memory_index._run(_job({"all": True})) == {"retokenized": 1, "embedded": 1}
    assert calls == ["nori:" + MARKER, "embed:" + MARKER]
    await db.refresh(record)
    assert "다람쥐" in (record.search_tokens or "")
    assert await db.scalar(select(MemoryEmbedding.record_id)) == record.id


async def test_opt_out_clears_existing_and_preserves_manual_management(
    client: AsyncClient, db: AsyncSession, calls: list[str]
) -> None:
    await _selected_model(db)
    record = _record(db, TEST_TENANT_ID, TEST_ORG_ID, MARKER)
    await db.commit()
    await memory_index._run(_job({"all": True}))
    assert calls == ["nori:" + MARKER, "embed:" + MARKER]
    calls.clear()
    response = await client.patch("/api/me/memory-settings", json={"memory_enabled": False})
    assert response.status_code == 200
    await _unindexed(db, record)
    blocked = await client.post(
        "/api/memories", json={"scope": "user", "content": MARKER + " 금지"}
    )
    assert blocked.status_code == 404
    assert (
        await client.patch(
            "/api/me/memory-settings", json={"memory_enabled": True, "memory_read_enabled": False}
        )
    ).status_code == 200
    created = await client.post(
        "/api/memories", json={"scope": "user", "content": MARKER + " 새 기록"}
    )
    assert created.status_code == 201
    saved = await db.get(MemoryRecord, UUID(created.json()["id"]))
    assert saved and saved.search_tokens is None and saved.content == MARKER + " 새 기록"
    assert await db.scalar(select(Job).where(Job.type == memory_index.INDEX_JOB)) is None
    assert not calls


@pytest.mark.parametrize("phase", ["nori", "embed"])
async def test_opt_out_during_dispatch_discards_late_projection(
    db: AsyncSession, phase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _selected_model(db)
    record = _record(db, TEST_TENANT_ID, TEST_ORG_ID, MARKER)
    await db.commit()
    sent = []

    async def disable() -> None:
        db.add(UserMemorySettings(user_id=TEST_USER_ID, memory_read_enabled=False))
        await db.commit()

    async def nori(text: str, *, timeout_ms: int) -> tuple[str, ...]:
        sent.append("nori")
        if phase == "nori":
            await disable()
        return ("다람쥐",)

    async def embed(_self: object, texts: list[str], *, seconds: float) -> list[np.ndarray]:
        sent.append("embed")
        if phase == "embed":
            await disable()
        return [memory_embedder.normalized([0, 1, 0])]

    monkeypatch.setattr(memory_index.settings, "opensearch_url", "http://nori.test")
    monkeypatch.setattr(memory_index.korean_terms, "nori_terms", nori)
    monkeypatch.setattr(memory_embedder.OpenAIShapedEmbedder, "embed", embed)
    assert await memory_index._run(_job({"all": True})) == {"retokenized": 0, "embedded": 0}
    assert sent == (["nori"] if phase == "nori" else ["nori", "embed"])
    await _unindexed(db, record)


async def test_prior_receipt_and_pinned_profile_stay_private_until_reenabled(
    db: AsyncSession,
) -> None:
    from app.schemas.memory import UserMemorySettingsUpdate
    from app.services import memory_profile
    from tests.test_memory_recall import _recall, _run, _save
    from tests.test_memory_service import _seed_agent

    agent, conversation = await _seed_agent(db)
    ctx = unit_context(TEST_USER_ID)
    fact = await _save(db, MARKER)
    root = await _run(db, conversation, agent, "다람쥐 관찰 일정 알려줘")
    assert MARKER in (await _recall(db, root)).block
    await memory_profile.pin(db, ctx, memory_id=fact.id)

    async def profile() -> str:
        result = await memory_profile.for_run(
            db, ctx, agent_id=agent, user_scope=True, agent_scope=True
        )
        return result.prompt

    assert MARKER in await profile()
    await memory_service.update_user_settings(
        db, ctx, UserMemorySettingsUpdate(memory_read_enabled=False)
    )
    resumed = await _run(db, conversation, agent, None, parent=root)
    recall = await _recall(db, resumed)
    assert not recall.block and not recall.records
    assert not await profile()
    assert MARKER in [
        line.text for line in (await memory_profile.view(db, ctx, "user_profile", None)).lines
    ]
    await memory_service.update_user_settings(
        db, ctx, UserMemorySettingsUpdate(memory_read_enabled=True)
    )
    assert MARKER in await profile()
