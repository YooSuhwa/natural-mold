"""A registered model gets the input limit that is on record for its very name, never a guess."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Model
from app.seed.default_models import backfill_default_model_context_windows
from app.services import model_input_limits, model_metadata, model_service
from app.services.model_catalog.merge import build_catalog
from app.services.model_input_limits import known_input_limit, library_input_limits
from app.services.model_metadata import enrich_model
from app.services.model_service import fill_catalog_facts
from tests.conftest import TestSession

LIBRARIES = {
    "openai": {"shared": {"max_input_tokens": 300_000}, "plain": {"max_input_tokens": 200_000}},
    "anthropic": {"shared": {"max_input_tokens": 100_000}, "broken": {"max_input_tokens": 0}},
}


def _row(limit: int, provider: str = "openai") -> dict[str, Any]:
    prices = {"input_cost_per_token": 1e-6, "output_cost_per_token": 4e-6}
    return {"litellm_provider": provider, "max_input_tokens": limit, **prices}


SOURCES = {
    "litellm": {
        "plain": _row(128_000),
        "shared": _row(400_000),
        "listed": _row(64_000),
        "groq/listed": _row(8_000, "groq"),
    },
    "ai_model_list": {
        "models": {"listed": {"aliases": ["openai/listed-2026-01-01"], "display_name": "L"}}
    },
}


@pytest.fixture
def libraries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_input_limits, "_LIBRARIES", LIBRARIES)


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The generated file, read the way the app reads it."""
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(build_catalog(SOURCES, {"providers": {}})), encoding="utf-8")
    monkeypatch.setattr(model_metadata, "_CATALOG_PATH", path)
    model_metadata.reset_catalog_cache()
    yield
    model_metadata.reset_catalog_cache()


@pytest.fixture
def no_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(model_metadata, "_CATALOG_PATH", tmp_path / "missing.json")
    model_metadata.reset_catalog_cache()
    yield
    model_metadata.reset_catalog_cache()


@pytest.mark.parametrize(
    ("provider", "name", "limit"),
    [
        ("openai", "plain", 200_000),
        ("openai", "shared", 300_000),
        ("openai_compatible", "shared", 100_000),
        ("anthropic", "plain", None),
        ("anthropic", "broken", None),
        ("openai_compatible", "plain-2", None),
    ],
)
@pytest.mark.usefixtures("libraries", "no_catalog")
def test_a_library_limit_comes_only_from_the_same_name(
    provider: str, name: str, limit: int | None
) -> None:
    assert known_input_limit(provider, name) == limit


@pytest.mark.parametrize("provider", ["openai", "openai_compatible"])
@pytest.mark.usefixtures("libraries", "catalog")
def test_the_lowest_limit_of_the_same_name_is_used(provider: str) -> None:
    assert known_input_limit(provider, "plain") == 128_000
    assert known_input_limit("openai", "shared") == 300_000
    assert known_input_limit("groq", "listed") == 8_000


@pytest.mark.parametrize("name", ["openai/listed", "listed:latest", "listed-2026-01-01", "Listed"])
@pytest.mark.usefixtures("libraries", "catalog")
def test_a_name_that_only_resembles_a_listed_one_has_no_known_limit(name: str) -> None:
    if name != "Listed":
        assert enrich_model(name)["context_window"]
    for provider in ("openai", "openai_compatible"):
        assert known_input_limit(provider, name) is None


@pytest.mark.parametrize(
    ("provider", "name"),
    [("anthropic", "claude-haiku-4-5"), ("openai", "gpt-5.4"), ("google_genai", "gemini-2.5-pro")],
)
def test_the_installed_libraries_still_list_input_limits(provider: str, name: str) -> None:
    (limit,) = library_input_limits(provider, name)
    assert limit >= 100_000, "라이브러리 자료에서 입력 한도의 이름이나 단위가 바뀌었는지 보세요."


@pytest.mark.parametrize(
    ("name", "typed", "saved"),
    [("plain", None, 128_000), ("plain", 50_000, 50_000), ("unlisted", None, None)],
)
@pytest.mark.usefixtures("libraries", "catalog")
async def test_a_new_model_keeps_what_was_typed(
    client: AsyncClient, name: str, typed: int | None, saved: int | None
) -> None:
    body = {"provider": "openai", "model_name": name, "display_name": name}
    created = await client.post("/api/models", json={**body, "context_window": typed})
    assert created.status_code == 201, created.text
    assert created.json()["context_window"] == saved


@pytest.mark.parametrize(
    ("before", "change", "after"),
    [
        (128_000, {"model_name": "listed"}, 64_000),
        (128_000, {"model_name": "unlisted"}, None),
        (128_000, {"model_name": "listed", "context_window": 128_000}, 128_000),
        (50_000, {"model_name": "listed"}, 50_000),
        (128_000, {"display_name": "다른 이름"}, 128_000),
        (50_000, {"context_window": None}, 128_000),
        (50_000, {"model_name": "listed", "context_window": None}, 64_000),
    ],
    ids=["known", "unknown", "typed again", "typed before", "same model", "blank", "blank renamed"],
)
@pytest.mark.usefixtures("libraries", "catalog")
async def test_a_changed_model_takes_the_known_limit_unless_one_was_typed(
    client: AsyncClient, db: AsyncSession, before: int, change: dict[str, Any], after: int | None
) -> None:
    body = {"provider": "openai", "model_name": "plain", "display_name": "P"}
    created = await client.post("/api/models", json={**body, "context_window": before})
    changed = await client.patch(f"/api/models/{created.json()['id']}", json=change)
    assert changed.status_code == 200, changed.text
    saved = await db.get_one(Model, UUID(created.json()["id"]), populate_existing=True)
    assert saved.context_window == after


@pytest.mark.parametrize("typed", [None, 50_000], ids=["blank", "typed"])
@pytest.mark.usefixtures("libraries", "catalog")
async def test_only_a_chat_model_takes_the_known_limit(
    client: AsyncClient, db: AsyncSession, typed: int | None
) -> None:
    body = {"provider": "openai", "model_name": "plain", "display_name": "V"}
    vectors = {**body, "kind": "embedding", "embedding_dimensions": 8, "context_window": typed}
    created = await client.post("/api/models", json=vectors)
    assert created.status_code == 201, created.text
    saved = await db.get_one(Model, UUID(created.json()["id"]))
    to_chat = {"kind": "chat", "embedding_dimensions": None}
    for change, limit in (
        ({}, typed),
        ({"model_name": "listed"}, typed),
        ({"model_name": "shared", "context_window": typed}, typed),
        ({**to_chat, "model_name": "listed"}, typed or 64_000),
    ):
        changed = await client.patch(f"/api/models/{saved.id}", json=change)
        assert changed.status_code == 200, changed.text
        await db.refresh(saved)
        assert saved.context_window == limit


@pytest.mark.parametrize("fill", [fill_catalog_facts, backfill_default_model_context_windows])
@pytest.mark.usefixtures("libraries", "catalog")
async def test_registered_models_get_the_limit_they_lack(db: AsyncSession, fill: Any) -> None:
    empty = Model(provider="openai", model_name="plain", display_name="E")
    typed = Model(provider="openai", model_name="shared", display_name="T", context_window=50_000)
    unknown = Model(provider="openai_compatible", model_name="unlisted", display_name="U")
    vectors = Model(
        provider="openai",
        model_name="plain",
        display_name="V",
        kind="embedding",
        embedding_dimensions=8,
    )
    db.add_all((empty, typed, unknown, vectors))
    await db.commit()
    for _ in range(2):
        await fill(db)
        await db.commit()
        assert [m.context_window for m in (empty, typed, unknown, vectors)] == [
            128_000,
            50_000,
            None,
            None,
        ]


@pytest.mark.usefixtures("libraries", "catalog", "concurrent_sqlite_sessions")
async def test_a_limit_typed_while_the_catalog_is_read_stays(db: AsyncSession) -> None:
    model = Model(provider="openai", model_name="plain", display_name="P")
    db.add(model)
    await db.commit()
    await db.refresh(model)
    await db.commit()
    assert model.context_window is None
    async with TestSession() as admin:
        await model_service.update_model(
            admin,
            model=await admin.get_one(Model, model.id),
            data=model_service.ModelUpdate(context_window=50_000),
        )
        await admin.commit()
    assert await fill_catalog_facts(db) == 0
    await db.commit()
    await db.refresh(model)
    assert model.context_window == 50_000
