from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.agent_api.dependencies import get_api_key_principal
from app.authz.policies import PRIVATE, authz_policy, policy_kind
from app.config import settings
from app.dependencies import (
    get_current_user,
    owned_conversation,
    require_platform_operator,
    require_saas_platform_operator,
    require_super_user,
    verify_csrf,
)
from app.main import create_app
from app.routers.conversation_ag_ui_v1_read import _stream_context
from app.routers.room_timeline import _opening


def registry(filename, size, fields):
    path = Path(__file__).resolve().parents[2] / "app" / "authz" / filename
    routes = {}
    for line in path.read_text().splitlines():
        key, *rest = [part.strip() for part in line.split("|")]
        assert len(rest) == fields and all(rest) and key not in routes
        if filename == "manual_auth_routes.txt":
            assert (
                tuple(rest[1:])
                == {
                    "_opening": ("session", "safe-method"),
                    "_stream_context": ("session", "safe-method"),
                    "require_public_share": ("share-token", "safe-method"),
                    "room_automations.locate_webhook": ("bearer", "no-cookie"),
                    "starts.authenticate": ("bearer", "no-cookie"),
                }[rest[0]]
            )
        routes[key] = rest[0]
    assert len(routes) == size
    return routes


def calls(node):
    for child in node.dependencies:
        yield child.call
        yield from calls(child)


def check(app, enabled):
    public = registry("public_routes.txt", 22, 2)
    manual = registry("manual_auth_routes.txt", 21, 3)
    operators = registry("operator_routes.txt", 43, 1)
    guards = {
        fn.__name__: fn
        for fn in (require_super_user, require_platform_operator, require_saas_platform_operator)
    }
    assert len(set(public) | set(manual) | set(operators)) == 86
    seen = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        kind = policy_kind(route.endpoint)
        graph = tuple(calls(route.dependant))
        for method in route.methods:
            key = f"{method} {route.path}"
            assert key not in seen, key
            seen.add(key)
            if key in public:
                assert kind == ("CATALOG" if public[key] == "카탈로그" else "PUBLIC"), key
                continue
            if key in manual:
                name = manual[key]
                if name in {"_opening", "_stream_context"}:
                    guard = _opening if name == "_opening" else _stream_context
                    assert guard in graph and kind in {"RES", "PRIVATE"}, key
                else:
                    assert kind == "SHARE_TOKEN" and name in {
                        "require_public_share",
                        "room_automations.locate_webhook",
                        "starts.authenticate",
                    }, key
                continue
            if kind == "KEY":
                assert get_api_key_principal in graph, key
                continue
            assert kind in {
                "PRIVATE",
                "SELF",
                "RES",
                "CANDIDATES",
                "CAP",
                "GOVERNANCE",
                "CATALOG",
                "SUPER",
                "E2E_ONLY",
            }, key
            assert get_current_user in graph, key
            assert (kind == "SUPER") == (key in operators), key
            if kind == "SUPER":
                assert guards[operators[key]] in graph, key
                if operators[key] == "require_platform_operator":
                    assert require_super_user in graph, key
            if kind == "E2E_ONLY":
                assert enabled and owned_conversation in graph, key
            if method not in {"GET", "HEAD", "OPTIONS"}:
                assert verify_csrf in graph, key
    assert public.keys() | manual.keys() | operators.keys() <= seen
    assert {
        "GET /api/approvals/runs/{run_id}/prepared-images",
        "POST /api/approvals/runs/{run_id}/prepared-images",
        "PATCH /api/agents/{agent_id}/tool-approval",
        "GET /api/agents/{agent_id}/team-policy",
        "PUT /api/agents/{agent_id}/team-policy",
        "GET /api/conversations/{conversation_id}/message-origins",
        "GET /api/conversations/{conversation_id}/team-messages",
        "POST /api/conversations/{conversation_id}/team-messages/{team_id}/{question_id}/decision",
        "GET /api/triggers/{trigger_id}/runs/{run_id}",
    } <= seen
    assert {
        "GET /api/moldy/drafts",
        "GET /api/moldy/drafts/{draft_id}",
        "POST /api/moldy/access/preview",
        "PUT /api/moldy/access",
    } <= seen
    assert "POST /api/agents/{agent_id}/image" not in seen
    assert len(seen) == (760 if enabled else 755)
    return seen


def test_registered_guards(monkeypatch):
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", False)
    default = check(create_app(), False)
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", True)
    app = create_app()
    extra = check(app, True)
    assert default <= extra
    assert extra - default == {
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute) and policy_kind(route.endpoint) == "E2E_ONLY"
        for method in route.methods
    }


def test_private_requires_session():
    app = FastAPI()

    @app.get("/probe")
    @authz_policy(PRIVATE("conversations"))
    async def probe():
        return {}

    with pytest.raises(AssertionError, match="GET /probe"):
        check(app, False)


def test_production_hides_docs_and_blocks_helpers(monkeypatch):
    from app.security.production_check import enforce_production_safety

    monkeypatch.setattr(settings, "app_env", "dev")
    assert {"/docs", "/redoc", "/openapi.json"} <= {
        getattr(r, "path", "") for r in create_app().routes
    }
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", False)
    app = create_app()
    assert app.openapi()["paths"]
    assert not any(
        getattr(r, "path", "").startswith(("/docs", "/redoc", "/openapi.json", "/api/e2e"))
        for r in app.routes
    )
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", True)
    with pytest.raises(RuntimeError, match="E2E_TEST_HELPERS_ENABLED"):
        enforce_production_safety(settings)


@pytest.mark.usefixtures("_client_audit_session")
async def test_anonymous_requests(monkeypatch, db):
    import re
    from unittest.mock import AsyncMock

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    from app import database
    from app.dependencies import get_db
    from app.models.audit_event import AuditEvent
    from app.routers import conversation_ag_ui_v1_read, room_timeline, shares
    from app.services import room_automations
    from app.workflows import starts
    from tests.conftest import TestSession, override_get_db

    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", True)
    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(room_timeline, "get_db", override_get_db)
    monkeypatch.setattr(
        room_automations,
        "platform_session",
        lambda reason: database.platform_session(reason, maker=TestSession),
    )
    app = create_app()
    app.dependency_overrides[get_db] = override_get_db
    public = registry("public_routes.txt", 22, 2)
    manual = registry("manual_auth_routes.txt", 21, 3)
    spies = {}
    for name, module, attr in [
        ("_opening", room_timeline, "get_current_user"),
        ("_stream_context", conversation_ag_ui_v1_read, "get_current_user"),
        ("require_public_share", shares, "require_public_share"),
        ("room_automations.locate_webhook", room_automations, "locate_webhook"),
        ("starts.authenticate", starts, "authenticate"),
    ]:
        spies[name] = AsyncMock(wraps=getattr(module, attr))
        monkeypatch.setattr(module, attr, spies[name])
    failures = {}
    checked = 0
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        for route in app.routes:
            if not isinstance(route, APIRoute):
                continue
            for method in route.methods:
                key = f"{method} {route.path}"
                if key in public:
                    continue
                checked += 1
                spy = spies.get(manual.get(key))
                if spy:
                    spy.reset_mock()
                path = re.sub(r"{[^}]+}", "ca02481e-dfb1-452e-995b-45a646297853", route.path)
                payload = {"event_id": "probe"} if path.startswith("/hooks/rooms/") else {}
                if route.body_field and "multipart" in getattr(
                    route.body_field.field_info, "media_type", ""
                ):
                    response = await http.request(
                        method, path, files={"file": ("probe.txt", b"probe", "text/plain")}
                    )
                elif method in ("GET", "DELETE"):
                    response = await http.request(method, path)
                else:
                    response = await http.request(method, path, json=payload)
                expected = 404 if policy_kind(route.endpoint) == "SHARE_TOKEN" else 401
                if response.status_code != expected or (spy and spy.await_count != 1):
                    failures[key] = response.status_code
    assert checked == 738
    assert not failures, str(failures)
    intake_denials = await db.scalars(
        select(AuditEvent).filter_by(
            action="auth.access_denied",
            target_id="/api/skill-intakes",
            reason_code="not_authenticated",
        )
    )
    assert {(row.event_metadata or {}).get("method") for row in intake_denials} == {"GET", "POST"}


@pytest.mark.parametrize("target", ["session", "csrf", "super", "manual", "key"])
def test_guard_removal_fails_review(monkeypatch, target):
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", False)
    app = create_app()

    async def impostor():
        return None

    def replace(node, guard):
        for child in node.dependencies:
            if child.call is guard:
                impostor.__name__ = guard.__name__
                child.call = impostor
            replace(child, guard)

    guard = {
        "session": get_current_user,
        "csrf": verify_csrf,
        "super": require_super_user,
        "manual": _opening,
        "key": get_api_key_principal,
    }[target]
    route = next(
        r
        for r in app.routes
        if isinstance(r, APIRoute)
        and guard in calls(r.dependant)
        and (target != "session" or r.path == "/api/templates")
    )
    replace(route.dependant, guard)
    with pytest.raises(AssertionError) as error:
        check(app, False)
    assert route.path in str(error.value)


async def test_regular_session_never_substitutes_for_operator_or_deployment_key(
    raw_client, raw_test_app, monkeypatch
):
    import re

    from tests.conftest import TestSession, register_session

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    login = await register_session(raw_client, email="member@example.org", name="Member")
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant")
    operators = registry("operator_routes.txt", 43, 1)
    expected_counts = {"SUPER": 43, "KEY": 11}
    for route in raw_test_app.routes:
        if not isinstance(route, APIRoute):
            continue
        kind = policy_kind(route.endpoint)
        if kind not in expected_counts:
            continue
        path = re.sub(r"{[^}]+}", "ca02481e-dfb1-452e-995b-45a646297853", route.path)
        for method in route.methods:
            key = f"{method} {route.path}"
            response = await raw_client.request(
                method,
                path,
                headers=login.headers(),
                json={} if method not in {"GET", "DELETE"} else None,
            )
            expected_counts[kind] -= 1
            status, code = (
                (403, "forbidden") if key in operators else (401, "AGENT_API_KEY_REQUIRED")
            )
            assert response.status_code == status, key
            assert response.json()["error"]["code"] == code, key
    assert expected_counts == {"SUPER": 0, "KEY": 0}


async def test_authenticated_manual_streams_require_organization_before_reading(
    raw_client, monkeypatch
):
    import re
    from unittest.mock import AsyncMock

    from app.dependencies import get_org_context
    from app.exceptions import AppError
    from app.routers import conversation_ag_ui_v1_read, room_timeline
    from tests.conftest import TestSession, override_get_db, register_session

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    monkeypatch.setattr(room_timeline, "get_db", override_get_db)
    await register_session(raw_client, email="streams@example.org", name="Reader")

    async def require_membership(request, user, db):
        context = await get_org_context(request, user, db)
        assert context.user_id == user.id and context.tenant_id and context.org_id
        raise AppError(code="org_probe_stopped", message="권한 확인 후 중단", status=403)

    spies = {}
    for name, module in (
        ("_opening", room_timeline),
        ("_stream_context", conversation_ag_ui_v1_read),
    ):
        spies[name] = AsyncMock(side_effect=require_membership)
        monkeypatch.setattr(module, "get_org_context", spies[name])
    checked = 0
    sample = "ca02481e-dfb1-452e-995b-45a646297853"
    for key, name in registry("manual_auth_routes.txt", 21, 3).items():
        if name not in spies:
            continue
        spy = spies[name]
        spy.reset_mock()
        method, route = key.split(" ")
        path = re.sub(r"{[^}]+}", sample, route)
        response = await raw_client.request(
            method, path, params={"attempt_no": 1, "assignment_ids": sample, "runId": sample}
        )
        assert response.status_code == 403, (key, response.status_code)
        assert response.json()["error"]["code"] == "org_probe_stopped", key
        spy.assert_awaited_once()
        checked += 1
    assert checked == 12


async def test_single_company_hides_all_saas_operator_routes(raw_client, monkeypatch):
    import re

    from tests.conftest import TestSession, register_session

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    login = await register_session(raw_client, email="local@example.org", name="Member")
    monkeypatch.setattr(settings, "deployment_mode", "single_tenant")
    checked = 0
    for key, name in registry("operator_routes.txt", 43, 1).items():
        if name != "require_saas_platform_operator":
            continue
        method, route = key.split(" ")
        path = re.sub(r"{[^}]+}", "ca02481e-dfb1-452e-995b-45a646297853", route)
        response = await raw_client.request(
            method,
            path,
            headers=login.headers(),
            json={} if method not in {"GET", "DELETE"} else None,
        )
        assert response.status_code == 404, key
        assert response.json()["error"]["code"] == "not_found", key
        checked += 1
    assert checked == 13
