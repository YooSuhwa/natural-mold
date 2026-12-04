"""Compare an operator-stopped Rooms installation with its live control instance."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this test.

import asyncio
from urllib.parse import urlsplit

import httpx
from room_http import checked, login


async def _feature(client: httpx.AsyncClient) -> dict:
    settings = (await checked(client, "GET", "/api/me/settings", 200)).json()["settings"]
    [room_feature] = [row for row in settings if row["key"] == "projects.rooms"]
    return room_feature


async def _verify(stopped_url: str, fixture: dict, normal_url: str) -> dict:
    room = fixture["rooms"]["b"]["id"]
    path = f"/api/rooms/{room}"
    requests = (
        ("list", "GET", "/api/rooms", {}),
        ("history", "GET", "/api/rooms", {"params": {"include_archived": "true"}}),
        ("detail", "GET", path, {}),
        ("participants", "GET", path + "/participants", {}),
        ("create", "POST", "/api/rooms", {"json": {}}),
    )
    results = {}
    for actor in ("owner", "member"):
        async with (
            httpx.AsyncClient(base_url=normal_url, timeout=15, trust_env=False) as normal,
            httpx.AsyncClient(base_url=stopped_url, timeout=15, trust_env=False) as stopped,
        ):
            for client in (normal, stopped):
                await login(client, fixture[actor], fixture["org_id"])
            assert (await _feature(normal))["value"] is True
            detail = await checked(normal, "GET", path, 200)
            assert detail.json()["id"] == room
            assert "can_view" in detail.json()["permissions"]
            feature = await _feature(stopped)
            assert feature["value"] is False
            assert (feature["source"], feature["blocked_by"], feature["reason"]) == (
                "operator",
                "operator",
                "operator_stop",
            )
            statuses = {}
            for name, method, target, kwargs in requests:
                response = await checked(stopped, method, target, 404, **kwargs)
                assert response.json()["error"]["code"] == "ROOM_NOT_FOUND"
                statuses[name] = response.status_code
            results[actor] = {"control_detail": detail.status_code, "operator_stop": statuses}
    return results


def verify_emergency(api_url: str, fixture: dict, normal_api_url: str) -> dict:
    for url in (api_url, normal_api_url):
        if urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Rooms acceptance requires loopback API instances")
    if api_url.rstrip("/") == normal_api_url.rstrip("/"):
        raise ValueError("Use distinct operator-stop and control instances")
    return asyncio.run(_verify(api_url, fixture, normal_api_url))
