"""An agent names its version in ``ETag``, and a save sends that value back as ``If-Match``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response

from app.services.tenants import versioning
from tests.test_agents import _create_agent, _create_model

STILL = datetime(2100, 1, 1, tzinfo=UTC)


@pytest.fixture
async def url(client: AsyncClient) -> str:
    return f"/api/agents/{await _create_agent(client, await _create_model(client))}"


async def _save(client: AsyncClient, url: str, version: str, **fields: Any) -> Response:
    return await client.put(url, json=fields, headers={"If-Match": version})


def _names_its_version(response: Response) -> str:
    tag = response.headers["ETag"]
    assert tag == versioning.etag(datetime.fromisoformat(response.json()["updated_at"]))
    return tag


async def test_the_later_of_two_saves_is_refused_and_can_be_repeated(
    client: AsyncClient, url: str
) -> None:
    opened = _names_its_version(await client.get(url))
    first = await _save(client, url, opened, system_prompt="from A")
    assert first.status_code == 200, first.text

    second = await _save(client, url, opened, description="from B")
    assert second.status_code == 409 and second.json()["error"]["code"] == "stale_version"
    latest = await client.get(url)
    assert (latest.json()["system_prompt"], latest.json()["description"]) == ("from A", "test")
    assert _names_its_version(latest) == _names_its_version(first) != opened

    assert (await _save(client, url, latest.headers["ETag"], description="B")).status_code == 200


async def test_the_time_in_the_body_still_names_the_version(client: AsyncClient, url: str) -> None:
    body = (await client.get(url)).json()
    saved = await _save(client, url, f'"{body["updated_at"]}"', name="Renamed")
    assert saved.status_code == 200, saved.text


async def test_changes_while_the_clock_stands_still_have_different_versions(
    client: AsyncClient, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return STILL

    tags = [_names_its_version(await client.get(url))]
    monkeypatch.setattr(versioning, "datetime", Frozen)
    for fields in ({"name": "One"}, {"name": "Two"}, {"system_prompt": "Three"}):
        saved = await _save(client, url, tags[-1], **fields)
        assert saved.status_code == 200, saved.text
        tags.append(_names_its_version(saved))
    tags.append(_names_its_version(await client.patch(f"{url}/favorite")))
    assert tags[1:] == [versioning.etag(STILL + timedelta(microseconds=n)) for n in range(4)]
    assert _names_its_version(await client.get(url)) == tags[-1]


async def test_a_new_agent_can_be_saved_with_the_version_it_came_with(
    client: AsyncClient,
) -> None:
    created = await client.post(
        "/api/agents",
        json={"name": "New", "system_prompt": "p", "model_id": await _create_model(client)},
    )
    assert created.status_code == 201, created.text
    url = f"/api/agents/{created.json()['id']}"
    saved = await _save(client, url, _names_its_version(created), name="Renamed")
    assert saved.status_code == 200, saved.text
