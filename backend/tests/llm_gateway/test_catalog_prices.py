"""Cache prices and the day a model ends reach the catalog under the name they belong to."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import verify_csrf
from app.models.model import Model
from app.services import model_metadata
from app.services.model_catalog.merge import build_catalog
from app.services.model_catalog.resolve import resolve_model
from app.services.model_catalog.validate import validate_catalog
from app.services.model_service import fill_catalog_facts
from tests.authz.e09_support import actions

PROVIDERS = {"providers": {}}


def _row(**values: Any) -> dict[str, Any]:
    base = {"litellm_provider": "openai", "input_cost_per_token": 1e-6}
    return {**base, "output_cost_per_token": 4e-6, **values}


LITELLM = {
    "gpt-small": _row(cache_read_input_token_cost=1e-7, deprecation_date="2027-01-14"),
    "gpt-small-2024-07-18": _row(deprecation_date="2026-07-23"),
    "gpt-small-2025-07-18": _row(deprecation_date="soon"),
    "claude-x": _row(litellm_provider="anthropic", cache_creation_input_token_cost=1.25e-6),
}
LIST = {
    "models": {
        "gpt-small": {
            "aliases": ["openai/gpt-small-2024-07-18", "openai/gpt-small-2025-07-18"],
            "display_name": "Small",
        }
    }
}


def test_a_dated_release_shares_prices_but_not_the_last_day() -> None:
    catalog = build_catalog({"litellm": LITELLM, "ai_model_list": LIST}, PROVIDERS)
    assert validate_catalog(catalog) == []

    alias = resolve_model(catalog, "openai", "gpt-small")
    dated = resolve_model(catalog, "openai", "gpt-small-2024-07-18")
    undated = resolve_model(catalog, "openai", "gpt-small-2025-07-18")

    for found in (alias, dated, undated):
        assert Decimal(str(found["cost_per_cache_read_token"])) == Decimal("1e-7")
    assert alias["retires_on"] == "2027-01-14"
    assert dated["retires_on"] == "2026-07-23"
    assert "retires_on" not in undated


def test_a_cache_write_price_is_kept() -> None:
    catalog = build_catalog({"litellm": LITELLM}, PROVIDERS)
    found = resolve_model(catalog, "anthropic", "claude-x")
    assert Decimal(str(found["cost_per_cache_write_token"])) == Decimal("1.25e-6")


def test_the_apps_own_name_for_google_finds_the_day() -> None:
    row = _row(litellm_provider="gemini", deprecation_date="2026-10-20")
    catalog = build_catalog({"litellm": {"gemini/gemini-x": row}}, PROVIDERS)
    assert resolve_model(catalog, "google_genai", "gemini-x")["retires_on"] == "2026-10-20"


async def test_registered_models_get_only_what_they_lack(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = build_catalog({"litellm": LITELLM}, PROVIDERS)
    monkeypatch.setattr(model_metadata, "_load_catalog", lambda: catalog)
    empty = Model(provider="openai", model_name="gpt-small", display_name="S")
    edited = Model(
        provider="openai",
        model_name="gpt-small-2024-07-18",
        display_name="D",
        retires_on=date(2026, 12, 31),
    )
    unknown = Model(provider="openai_compatible", model_name="in-house", display_name="H")
    db.add_all((empty, edited, unknown))
    await db.flush()

    assert await fill_catalog_facts(db) == 1
    assert (empty.cost_per_cache_read_token, empty.retires_on) == (
        Decimal("1e-7"),
        date(2027, 1, 14),
    )
    assert edited.retires_on == date(2026, 12, 31)
    assert (unknown.cost_per_cache_read_token, unknown.retires_on) == (None, None)
    assert await fill_catalog_facts(db) == 0


async def test_a_successor_is_another_chat_model(client: AsyncClient, db: AsyncSession) -> None:
    old, new, vectors = (
        Model(provider="openai", model_name=name, display_name=name, kind=kind, **extra)
        for name, kind, extra in (
            ("old", "chat", {}),
            ("new", "chat", {}),
            ("vectors", "embedding", {"embedding_dimensions": 8}),
        )
    )
    db.add_all((old, new, vectors))
    await db.commit()
    url = f"/api/models/{old.id}"
    headers = {"If-Match": (await client.get(url)).headers["ETag"]}
    for wrong in (old.id, vectors.id):
        assert (
            await client.patch(url, headers=headers, json={"successor_model_id": str(wrong)})
        ).status_code == 422
    saved = await client.patch(url, headers=headers, json={"successor_model_id": str(new.id)})
    assert saved.json()["successor_model_id"] == str(new.id), saved.text


async def test_a_successor_must_still_be_available_on_the_edited_retirement_day(
    client: AsyncClient, db: AsyncSession
) -> None:
    last_day = datetime.now(UTC).date() + timedelta(days=2)
    old = Model(provider="openai", model_name="old", display_name="Old")
    new = Model(provider="openai", model_name="new", display_name="New", retires_on=last_day)
    db.add_all([old, new])
    await db.commit()
    url = f"/api/models/{old.id}"
    earlier = (last_day - timedelta(days=1)).isoformat()
    saved = await client.patch(
        url,
        headers={"If-Match": (await client.get(url)).headers["etag"]},
        json={"retires_on": earlier, "successor_model_id": str(new.id)},
    )
    assert saved.status_code == 200, saved.text
    invalid = await client.patch(
        url,
        headers={"If-Match": saved.headers["etag"]},
        json={"retires_on": last_day.isoformat()},
    )
    assert invalid.status_code == 422
    current = (await client.get(url)).json()
    assert (current["retires_on"], current["successor_model_id"]) == (earlier, str(new.id))


async def test_price_and_retirement_writes_require_csrf_even_for_the_operator(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Model(provider="openai", model_name="original", display_name="Original")
    db.add(model)
    await db.commit()
    url = f"/api/models/{model.id}"
    before = await client.get(url)
    monkeypatch.delitem(test_app.dependency_overrides, verify_csrf)
    write = await client.patch(
        url,
        headers={"If-Match": before.headers["etag"]},
        json={"retires_on": "2031-12-31", "cost_per_cache_read_token": 0},
    )
    assert write.status_code == 403 and write.json()["error"]["code"] == "csrf_mismatch"
    assert (await client.get(url)).json() == before.json()


async def test_new_price_and_retirement_edits_use_the_version_the_operator_loaded(
    client: AsyncClient, db: AsyncSession
) -> None:
    original = Model(provider="openai", model_name="cheap", display_name="Cheap")
    db.add(original)
    await db.commit()
    url = f"/api/models/{original.id}"
    first = await client.get(url)
    assert first.status_code == 200
    version = first.headers["ETag"]
    assert version == first.json()["version"]
    body = {"cost_per_cache_read_token": 0, "retires_on": "2031-12-31"}
    assert (await client.patch(url, json=body)).status_code == 409
    saved = await client.patch(url, headers={"If-Match": version}, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["cost_per_cache_read_token"] == 0
    audit = next(event for event in await actions(original.id) if event.action == "model.update")
    assert audit.target_type == "model" and audit.outcome == "success"
    assert audit.event_metadata and set(body) <= set(audit.event_metadata["changed_fields"])
    assert saved.json()["version"] == saved.headers["ETag"] != version
    stale = await client.patch(url, json={"retires_on": None}, headers={"If-Match": version})
    assert stale.status_code == 409
    assert (await client.get(url)).json()["retires_on"] == "2031-12-31"
    bad = await client.patch(
        url, json={"cost_per_cache_write_token": -1}, headers={"If-Match": saved.headers["ETag"]}
    )
    assert bad.status_code == 422


@pytest.mark.parametrize("owner", ["openai", "x-ai"])
async def test_openrouter_retirement_uses_the_registered_full_id(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, owner: str
) -> None:
    name = "shared-model"
    full_id = f"{owner}/{name}"
    router = {
        "id": full_id,
        "expiration_date": "2032-02-03",
        "pricing": {"input_cache_read": "0.00000011"},
    }
    sources = {"openrouter": {"data": [router]}}
    direct_provider = "xai" if owner == "x-ai" else owner
    catalog = build_catalog(sources, PROVIDERS)
    assert validate_catalog(catalog) == []
    assert "retires_on" not in resolve_model(catalog, direct_provider, name)
    assert "retires_on" not in resolve_model(catalog, "openrouter", full_id + ":preview")
    lite = {name: _row(litellm_provider=direct_provider, deprecation_date="2034-11-22")}
    catalog = build_catalog({**sources, "litellm": lite}, PROVIDERS)
    monkeypatch.setattr(model_metadata, "_load_catalog", lambda: catalog)
    via_router = Model(provider="openrouter", model_name=full_id, display_name="Router")
    direct = Model(
        provider=direct_provider,
        model_name=name,
        display_name="Direct",
        cost_per_cache_read_token=Decimal(0),
    )
    db.add_all([via_router, direct])
    await db.flush()
    await fill_catalog_facts(db)
    assert via_router.retires_on == date(2032, 2, 3)
    assert direct.retires_on == date(2034, 11, 22)
    assert via_router.cost_per_cache_read_token == Decimal("0.00000011")
    assert direct.cost_per_cache_read_token == 0


def test_model_list_retirement_needs_an_exact_provider_name() -> None:
    entry = {
        "aliases": ["openai/mini", "openai/mini-2026-01-01", "anthropic/latest"],
        "deprecation_date": "2032-06-01",
    }
    catalog = build_catalog({"ai_model_list": {"models": {"mini": entry}}}, PROVIDERS)
    assert validate_catalog(catalog) == []
    assert resolve_model(catalog, "openai", "mini")["retires_on"] == "2032-06-01"
    assert "retires_on" not in resolve_model(catalog, "openai", "mini-2026-01-01")
    assert "retires_on" not in resolve_model(catalog, "anthropic", "latest")
    assert "retires_on" not in resolve_model(catalog, "anthropic", "mini")
