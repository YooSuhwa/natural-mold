"""Ordinary authenticated product clients for the isolated Rooms acceptance stack."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this test.

from typing import Any

import httpx


async def checked(
    client: httpx.AsyncClient, method: str, path: str, status: int, **kwargs: Any
) -> httpx.Response:
    response = await client.request(method, path, **kwargs)
    if response.status_code != status:
        # Token, cookie, user, policy and SQL payloads must stay out of evidence and logs.
        code = ""
        try:
            body = response.json()
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                code = str(body["error"].get("code", ""))[:80]
        except ValueError:
            pass
        raise AssertionError(
            f"{method} {path}: expected {status}, got {response.status_code} {code}"
        )
    return response


async def select_org(client: httpx.AsyncClient, org_id: str) -> None:
    selected = await checked(client, "POST", "/api/me/active-org", 200, json={"org_id": org_id})
    assert selected.json()["org_id"] == org_id, "The organization switch did not take effect"


async def login(client: httpx.AsyncClient, account: dict, org_id: str) -> None:
    response = await checked(
        client,
        "POST",
        "/api/auth/login",
        200,
        json={"email": account["email"], "password": account["password"]},
    )
    signed_in = response.json()
    assert signed_in["user"]["id"] == account["id"], "Different user authenticated"
    client.headers["X-CSRF-Token"] = signed_in["csrf_token"]
    await select_org(client, org_id)


async def give(
    owner: httpx.AsyncClient,
    kind: str,
    object_id: str,
    subject_type: str,
    subject_id: str,
    level: str,
) -> str:
    response = await checked(
        owner,
        "POST",
        f"/api/resources/{kind}/{object_id}/grants",
        201,
        json={
            "principal": {"type": subject_type, "id": subject_id},
            "level": level,
            "confirm_delegation": kind == "agent",
        },
    )
    grant = response.json()
    assert grant["principal"] == {"type": subject_type, "id": subject_id}
    assert grant["level"] == level
    if kind == "room":
        assert grant["projection_status"] == "confirmed"
    return grant["grant_id"]


async def revoke(owner: httpx.AsyncClient, grant_id: str) -> None:
    await checked(owner, "DELETE", f"/api/grants/{grant_id}", 204)


async def list_rooms(client: httpx.AsyncClient, **params: Any) -> list[dict]:
    result = await checked(client, "GET", "/api/rooms", 200, params={"limit": 50, **params})
    return result.json()["items"]


async def roster(client: httpx.AsyncClient, room_id: str) -> dict:
    return (await checked(client, "GET", f"/api/rooms/{room_id}/participants", 200)).json()
