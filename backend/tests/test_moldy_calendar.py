import importlib
from datetime import UTC, date, datetime, time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.credentials import service
from app.credentials.creation import CredentialCreation
from app.credentials.registry import registry
from app.models.user import User
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.conftest import TEST_USER_ID

KEY = "google_calendar_read_oauth2"
SCOPES = {
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.readonly",
}


@pytest.mark.parametrize("grant", ["approved", "cancel", "missing", "broader", "partial"])
async def test_calendar_grant_is_personal_read_only_and_requires_consent(
    db, client, monkeypatch, grant
):
    assert registry.get(KEY) is not None
    ctx = unit_context(TEST_USER_ID)
    if await db.get(User, TEST_USER_ID) is None:
        db.add(User(id=TEST_USER_ID, name="Calendar", email="calendar@example.com"))
        await db.commit()
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key=KEY,
            name="Personal Calendar",
            data={"client_id": "test", "client_secret": "local"},
        ),
        ctx,
    )
    await db.commit()
    assert cred.status == "auth_needed"
    started = await client.post(f"/api/oauth2-credential/auth/{cred.id}")
    assert started.status_code == 200
    url = urlsplit(started.json()["authorization_url"])
    query = parse_qs(url.query)
    assert url.hostname == "accounts.google.com" and set(query["scope"][0].split()) == SCOPES
    assert query["prompt"] == ["consent"] and query["code_challenge_method"] == ["S256"]
    google = importlib.import_module("app.credentials.definitions.google_workspace_oauth2")

    def provider(req):
        assert str(req.url) == "https://oauth2.googleapis.com/token"
        assert "code_verifier" in parse_qs(req.content.decode())
        data = {"access_token": "test", "refresh_token": "offline"}
        if grant != "missing":
            scopes = (
                SCOPES | {"https://www.googleapis.com/auth/gmail.send"}
                if grant == "broader"
                else SCOPES
            )
            data["scope"] = next(iter(scopes)) if grant == "partial" else " ".join(scopes)
        return httpx.Response(200, json=data)

    monkeypatch.setattr(
        google,
        "outbound_http_client",
        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )
    if grant == "cancel":
        return
    res = await client.get(
        "/api/oauth2-credential/callback", params={"state": query["state"][0], "code": "local"}
    )
    await db.refresh(cred)
    if grant != "approved":
        assert res.status_code == 400 and cred.status == "auth_needed"
        return
    assert res.status_code == 200 and cred.status == "active"
    payload = service.decrypt_data(cred.data_encrypted)
    assert set(payload["scope"].split()) == SCOPES and payload["oauth_connected_at"]


def test_scheduled_instant_respects_weekdays_and_dst():
    from app.services.moldy_calendar import next_firing

    zone = "America/New_York"
    assert next_firing(datetime(2026, 3, 8, 6, tzinfo=UTC), zone, time(2, 30), False) == datetime(
        2026, 3, 8, 7, tzinfo=UTC
    )
    assert next_firing(datetime(2026, 11, 1, 5, tzinfo=UTC), zone, time(1, 30), False) == datetime(
        2026, 11, 1, 5, 30, tzinfo=UTC
    )
    assert next_firing(
        datetime(2026, 11, 1, 5, 30, tzinfo=UTC), zone, time(1, 30), False
    ) == datetime(2026, 11, 2, 6, 30, tzinfo=UTC)
    assert next_firing(
        datetime(2026, 3, 6, 0, tzinfo=UTC), "Asia/Seoul", time(9), True
    ) == datetime(2026, 3, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("second", "expected"), [(200, "ok"), (503, "partial"), (401, "reconnect")]
)
async def test_calendar_overlap_pagination_and_minimal_private_projection(second, expected):
    from app.services.moldy_calendar import day_events

    def item(key, start, end):
        return {"id": key, "summary": key, "start": {"dateTime": start}, "end": {"dateTime": end}}

    calls = []

    def provider(req):
        calls.append(req)
        assert req.method == "GET" and req.url.host == "www.googleapis.com"
        assert req.url.params["timeMin"] == "2026-03-08T05:00:00+00:00"
        assert req.url.params["timeMax"] == "2026-03-09T04:00:00+00:00"
        assert req.url.params["singleEvents"] == "true"
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "items": [
                        item("before", "2026-03-08T04:00Z", "2026-03-08T05:00Z"),
                        item("overlap", "2026-03-08T04:00Z", "2026-03-08T05:01Z"),
                        item("after", "2026-03-09T04:00Z", "2026-03-09T05:00Z"),
                        {"status": "cancelled"},
                        {
                            "id": "day",
                            "summary": "private details",
                            "visibility": "private",
                            "start": {"date": "2026-03-08"},
                            "end": {"date": "2026-03-09"},
                        },
                    ],
                    "nextPageToken": "next",
                },
            )
        assert req.url.params["pageToken"] == "next"
        return httpx.Response(
            second, json={"items": [item("meeting", "2026-03-08T06:00Z", "2026-03-08T06:30Z")]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        result = await day_events(
            client, "personal@example.com", date(2026, 3, 8), "America/New_York"
        )
    assert len(calls) == 2 and result.status == expected
    assert "private details" not in str(result)
    if second == 401:
        assert not result.entries
    else:
        assert [e.summary for e in result.entries] == ["overlap", None] + (
            ["meeting"] if second == 200 else []
        )
        assert result.entries[1].all_day


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"items": []}, "empty"),
        ({"items": [{}]}, "partial"),
        ({"items": [], "nextPageToken": "loop"}, "partial"),
        ({}, "unavailable"),
    ],
)
async def test_calendar_never_treats_missing_incomplete_or_repeated_pages_as_empty(payload, status):
    from app.services.moldy_calendar import day_events

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    ) as client:
        result = await day_events(client, "primary", date(2026, 3, 8), "Asia/Seoul")
    assert result.status == status


async def test_calendar_rejects_shared_or_forged_grants(db, client):
    from app.exceptions import AppError

    if await db.get(User, TEST_USER_ID) is None:
        db.add(User(id=TEST_USER_ID, name="Calendar", email="calendar@example.com"))
        await db.commit()
    for shared, extra in [
        (True, {}),
        (False, {"access_token": "not-a-grant"}),
        (False, {"oauth_connected_at": "forged"}),
    ]:
        with pytest.raises(AppError) as denied:
            await create_test_credential(
                db,
                CredentialCreation(
                    definition_key=KEY,
                    name="Calendar",
                    is_shared=shared,
                    data={"client_id": "local", "client_secret": "test", **extra},
                ),
                unit_context(TEST_USER_ID),
            )
        assert denied.value.status == 422
