"""Memory recall on real PostgreSQL with RLS on and a non-owner app role (순번 15, PR-B2).

The i22 tables (vectors, recall records, profile documents) are company rows: another
company's session sees none of them, and recall runs under its statement time limit.
Lane only (``-m integration``).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import numpy as np
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import database
from app.authz.org_context import OrgContext
from app.config import Settings, settings
from app.database import tenant_session
from app.models.memory import (
    MemoryEmbedding,
    MemoryProfileDoc,
    MemoryRecall,
    MemoryRecallRun,
    MemoryRecord,
)
from app.models.user import User
from app.schemas.memory import UserMemorySettingsUpdate
from app.services import (
    memory_embedder,
    memory_index,
    memory_lifecycle,
    memory_recall,
    memory_service,
)
from app.text.korean_terms import FALLBACK_ANALYZER, fallback_terms
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab

pytestmark = pytest.mark.integration
Maker = async_sessionmaker[database.ShieldedAsyncSession]


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


@pytest.fixture(autouse=True)
def rls_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)


@pytest.fixture
async def app_maker(lab: RlsLab) -> AsyncIterator[Maker]:
    engine = create_async_engine(async_url(lab.app_url), pool_size=4)
    try:
        yield async_sessionmaker(engine, class_=database.ShieldedAsyncSession)
    finally:
        await engine.dispose()


def _person(lab: RlsLab, tenant: UUID) -> OrgContext:
    org, user = uuid4(), uuid4()
    with lab.admin.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO organizations (id, tenant_id, name, slug, status, is_default, "
                "settings, authz_epoch, created_at, updated_at) VALUES (:id, :tenant, 'Org', "
                ":slug, 'active', false, '{}', 0, now(), now())"
            ),
            {"id": org, "tenant": tenant, "slug": f"o-{org.hex[:10]}"},
        )
        connection.execute(
            sa.insert(User).values(
                id=user, email=f"{user.hex[:10]}@test.com", name="P", is_active=True
            )
        )
    return OrgContext(org_id=org, tenant_id=tenant, user_id=user)


def _memories(lab: RlsLab, who: OrgContext, texts: list[str]) -> list[UUID]:
    ids = [uuid4() for _ in texts]
    with lab.admin.begin() as connection:
        for record_id, text in zip(ids, texts, strict=True):
            connection.execute(
                sa.insert(MemoryRecord).values(
                    id=record_id,
                    org_id=who.org_id,
                    tenant_id=who.tenant_id,
                    user_id=who.user_id,
                    scope="user",
                    content=text,
                    store_path="/memories/user",
                    search_tokens=" ".join(fallback_terms(text)),
                    search_tokens_analyzer=FALLBACK_ANALYZER,
                )
            )
    return ids


async def test_another_company_sees_none_of_the_recall_rows(lab: RlsLab, app_maker: Maker) -> None:
    a = _person(lab, lab.tenant_a)
    [record_id] = _memories(lab, a, ["배포 전에는 세션 설정을 확인한다"])
    scoped = {"org_id": a.org_id, "tenant_id": a.tenant_id, "user_id": a.user_id}
    with lab.admin.begin() as connection:
        connection.execute(
            sa.insert(MemoryEmbedding).values(
                id=uuid4(),
                org_id=a.org_id,
                tenant_id=a.tenant_id,
                record_id=record_id,
                user_id=a.user_id,
                model="m",
                dimensions=3,
                text_hash="h",
                vector=memory_embedder.to_bytes(memory_embedder.normalized([1, 0, 0])),
            )
        )
        connection.execute(
            sa.insert(MemoryRecallRun).values(
                id=uuid4(), run_id="run-a", mode="fresh", tokens=1, dropped=0, **scoped
            )
        )
        connection.execute(
            sa.insert(MemoryRecall).values(
                id=uuid4(), run_id="run-a", record_id=record_id, path="auto", **scoped
            )
        )
        connection.execute(
            sa.insert(MemoryProfileDoc).values(
                id=uuid4(), kind="user_profile", lines=[{"id": "1", "text": "x"}], **scoped
            )
        )
    tables = (MemoryEmbedding, MemoryRecallRun, MemoryRecall, MemoryProfileDoc)
    b = _person(lab, lab.tenant_b)
    async with tenant_session(b, maker=app_maker) as db:
        for model in tables:
            assert await db.scalar(sa.select(sa.func.count()).select_from(model)) == 0
    async with tenant_session(a, maker=app_maker) as db:
        for model in tables:
            assert await db.scalar(sa.select(sa.func.count()).select_from(model)) == 1


async def test_recall_ranks_on_postgres_within_its_time_limit(
    lab: RlsLab, app_maker: Maker
) -> None:
    who = _person(lab, lab.tenant_a)
    filler = [f"프로젝트 {i}번 회의는 매주 {i % 7}요일에 한다" for i in range(1000)]
    [wanted] = _memories(lab, who, ["배포 전에는 세션 설정을 꼭 확인한다"])
    _memories(lab, who, filler)
    query = memory_recall.Query.of(["세션을 확인했나요?"])
    filters = memory_recall.Filters(scopes="user", agent_id=None)
    timings = []
    for _ in range(5):
        async with tenant_session(who, maker=app_maker) as db:
            started = time.perf_counter()
            await memory_recall._set_statement_timeout(db)
            ranked = await memory_recall.rank(db, who, query, filters, embedder=None)
            timings.append(time.perf_counter() - started)
        assert [item.record.id for item in ranked.items][:1] == [wanted]
    print(f"recall over 1001 memories: best {min(timings) * 1000:.0f} ms")
    limit = Settings.model_fields["memory_recall_statement_timeout_ms"].default
    assert min(timings) * 1000 < limit


@pytest.mark.parametrize(
    ("prior", "effective_ms"), [("30s", 20_000), ("15s", 15_000), ("0", 20_000)]
)
async def test_vector_timeout_preserves_caller_and_keyword_fallback(
    lab: RlsLab, app_maker: Maker, monkeypatch: pytest.MonkeyPatch, prior: str, effective_ms: int
) -> None:
    who = _person(lab, lab.tenant_a)
    content = "cobalt pigment"
    [record_id] = _memories(lab, who, [content])
    vector = memory_embedder.normalized([1, 0, 0])
    model = memory_embedder.OpenAIShapedEmbedder("test-model", 3, None, "https://unused.invalid")
    with lab.admin.begin() as admin:
        admin.execute(
            sa.insert(MemoryEmbedding).values(
                record_id=record_id,
                user_id=who.user_id,
                org_id=who.org_id,
                tenant_id=who.tenant_id,
                model=model.model,
                dimensions=model.dimensions,
                text_hash=memory_embedder.text_hash(content),
                vector=memory_embedder.to_bytes(vector),
            )
        )
    observed_budgets: list[int] = []
    sqlstates: list[str | None] = []
    score_vectors = memory_recall._vector_scores

    async def observe(
        db: AsyncSession,
        context: OrgContext,
        records: list[MemoryRecord],
        embedder: memory_embedder.MemoryEmbedder,
        query_vectors: list[np.ndarray],
    ) -> tuple[dict[UUID, float], int]:
        budget = await db.scalar(
            sa.text("SELECT setting::int FROM pg_settings WHERE name = 'statement_timeout'")
        )
        assert isinstance(budget, int)
        observed_budgets.append(budget)
        try:
            return await score_vectors(db, context, records, embedder, query_vectors)
        except DBAPIError as error:
            sqlstates.append(getattr(error.orig, "sqlstate", None))
            raise

    monkeypatch.setattr(memory_recall, "_vector_scores", observe)

    query = memory_recall.Query.of(["cobalt"])
    filters = memory_recall.Filters("user", None)

    async def rank(limit_ms: int) -> memory_recall.Ranked:
        async with tenant_session(who, maker=app_maker) as db:
            await memory_recall._set_statement_timeout(db)
            keyword = await memory_recall.rank(db, who, query, filters, embedder=None)
            assert not keyword.vector_used and keyword.fallback is None
            assert [item.record.id for item in keyword.items] == [record_id]

            await db.execute(
                sa.text("SELECT set_config('statement_timeout', :prior, true)"), {"prior": prior}
            )
            pid = await db.scalar(sa.text("SELECT pg_backend_pid()"))
            monkeypatch.setattr(settings, "memory_recall_statement_timeout_ms", limit_ms)
            async with asyncio.timeout(30):
                result = await memory_recall.rank(
                    db,
                    who,
                    query,
                    filters,
                    embedder=model,
                    query_vectors=[vector],
                    candidate_floor=0.8,
                )
            assert await db.scalar(sa.text("SHOW statement_timeout")) == prior
            assert await db.scalar(sa.text("SELECT pg_backend_pid()")) == pid
            assert [item.record.id for item in result.items] == [record_id]
            return result

    healthy = await rank(20_000)
    assert healthy.vector_used and healthy.fallback is None
    with lab.admin.begin() as blocker:
        blocker.execute(sa.text("LOCK TABLE memory_embeddings IN ACCESS EXCLUSIVE MODE"))
        fallback = await rank(100)
    assert not fallback.vector_used and fallback.fallback == "index_unavailable"
    assert observed_budgets == [effective_ms, 100]
    assert sqlstates == ["57014"]


async def test_opt_out_while_saving_and_retention_are_scoped(
    lab: RlsLab, app_maker: Maker, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _person(lab, lab.tenant_a)
    sibling = replace(_person(lab, lab.tenant_a), user_id=owner.user_id)
    colleague = replace(_person(lab, lab.tenant_a), org_id=owner.org_id)
    other = _person(lab, lab.tenant_b)
    marker = "다람쥐 관찰 일정"
    ids = [_memories(lab, ctx, [marker])[0] for ctx in (owner, sibling, colleague, other)]
    with lab.admin.begin() as connection:
        for ctx, rid in zip((owner, sibling, colleague, other), ids, strict=True):
            connection.execute(
                sa.insert(MemoryEmbedding).values(
                    id=uuid4(),
                    org_id=ctx.org_id,
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    record_id=rid,
                    model="m",
                    dimensions=3,
                    text_hash="h",
                    vector=memory_embedder.to_bytes(memory_embedder.normalized([1, 0, 0])),
                )
            )

    async def delayed(text: str, *, timeout_ms: int | None = None) -> tuple[str, ...]:
        assert text == marker
        async with tenant_session(owner, maker=app_maker) as switch:
            async with asyncio.timeout(30):
                await memory_service.update_user_settings(
                    switch, owner, UserMemorySettingsUpdate(memory_enabled=False)
                )
        return ("다람쥐",)

    monkeypatch.setattr(memory_index.settings, "opensearch_url", "http://nori.test")
    monkeypatch.setattr(memory_index.korean_terms, "nori_terms", delayed)
    async with tenant_session(owner, maker=app_maker) as writer:
        record = await writer.get(MemoryRecord, ids[0], with_for_update=True)
        assert record
        await memory_index.on_saved(writer, owner, record)
        await writer.commit()

    def check(expected: set[UUID]) -> None:
        with lab.admin.begin() as connection:
            preserved = connection.execute(
                sa.select(
                    MemoryRecord.id,
                    MemoryRecord.content,
                    MemoryRecord.search_tokens,
                    MemoryRecord.search_tokens_analyzer,
                ).where(MemoryRecord.id.in_(ids))
            ).all()
            assert len(preserved) == len(ids)
            for rid, content, tokens, analyzer in preserved:
                assert content == marker
                if rid in expected:
                    assert "다람쥐" in tokens and analyzer
                else:
                    assert tokens is None and analyzer is None
            assert (
                set(
                    connection.scalars(
                        sa.select(MemoryEmbedding.record_id).where(
                            MemoryEmbedding.record_id.in_(ids)
                        )
                    )
                )
                == expected
            )

    check(set(ids[1:]))
    async with tenant_session(sibling, maker=app_maker) as db:
        assert not await memory_index._eligible_records(
            db, sibling.tenant_id, sibling.org_id, [ids[1]]
        )
        assert not await memory_lifecycle.purge_expired(
            db,
            org_id=sibling.org_id,
            tenant_id=sibling.tenant_id,
            experience_days=None,
            now=datetime.now(UTC).replace(tzinfo=None),
        )
    check(set(ids[2:]))
