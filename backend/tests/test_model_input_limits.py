"""A registered model gets the input limit that is on record for it, never a guess."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Model
from app.seed.default_models import backfill_default_model_context_windows
from app.services import model_service
from app.services.model_service import fill_catalog_facts, known_input_limit

TABLES = {
    "openai": {"shared": {"max_input_tokens": 300_000}, "plain": {"max_input_tokens": 200_000}},
    "anthropic": {"shared": {"max_input_tokens": 100_000}, "broken": {"max_input_tokens": 0}},
}


@pytest.fixture(autouse=True)
def records(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    catalog: dict[str, Any] = {}
    monkeypatch.setattr(model_service, "_LIBRARY_PROFILES", TABLES)
    monkeypatch.setattr(model_service, "enrich_model", lambda name: catalog.get(name, {}))
    return catalog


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
def test_a_limit_comes_only_from_the_same_name(provider: str, name: str, limit: int | None) -> None:
    assert known_input_limit(provider, name) == limit


def test_the_lower_of_the_library_and_the_catalog_is_used(records: dict[str, Any]) -> None:
    records["openai/plain"] = {"context_window": 128_000}
    records["openai/shared"] = {"context_window": 400_000}
    records["openai/listed"] = {"context_window": 64_000}
    assert known_input_limit("openai", "plain") == 128_000
    assert known_input_limit("openai", "shared") == 300_000
    assert known_input_limit("openai", "listed") == 64_000


@pytest.mark.parametrize(
    ("name", "typed", "saved"),
    [("plain", None, 200_000), ("plain", 50_000, 50_000), ("in-house", None, None)],
)
async def test_a_new_model_keeps_what_was_typed(
    client: AsyncClient, name: str, typed: int | None, saved: int | None
) -> None:
    body = {"provider": "openai", "model_name": name, "display_name": name}
    created = await client.post("/api/models", json={**body, "context_window": typed})
    assert created.status_code == 201, created.text
    assert created.json()["context_window"] == saved


@pytest.mark.parametrize("fill", [fill_catalog_facts, backfill_default_model_context_windows])
async def test_registered_models_get_the_limit_they_lack(db: AsyncSession, fill: Any) -> None:
    empty = Model(provider="openai", model_name="plain", display_name="E")
    typed = Model(provider="openai", model_name="shared", display_name="T", context_window=50_000)
    unknown = Model(provider="openai_compatible", model_name="in-house", display_name="U")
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
            200_000,
            50_000,
            None,
            None,
        ]
