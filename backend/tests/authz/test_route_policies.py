"""Every live route declares a policy, including opt-in E2E helper routers."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.authz.policies import policy_kind, policy_of, register_legacy_policies
from app.config import settings
from app.main import create_app

BASELINE = Path(__file__).with_name("legacy_routes.txt")


@pytest.fixture
def all_routes(monkeypatch):
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", True)
    app = create_app()
    return [route for route in app.routes if isinstance(route, APIRoute)]


def test_every_route_declares_policy_when_all_routers_are_enabled(all_routes):
    missing = [route.path for route in all_routes if policy_of(route.endpoint) is None]
    assert missing == []


def test_legacy_route_set_cannot_grow_when_an_endpoint_is_added(all_routes):
    allowed = set(BASELINE.read_text().splitlines())
    legacy = {
        f"{method} {route.path}"
        for route in all_routes
        if policy_kind(route.endpoint) == "LEGACY"
        for method in route.methods
    }
    # Then: replacing an old route with a new legacy route also fails, even at equal counts.
    assert legacy <= allowed
    assert len(legacy) <= 0


def test_e2e_helpers_have_distinct_policy_when_enabled(all_routes):
    helpers = [route for route in all_routes if route.path.startswith("/api/e2e/")]
    assert len(helpers) == 5
    assert all(policy_kind(route.endpoint) == "E2E_ONLY" for route in helpers)


def test_missing_policy_is_detectable_when_new_route_is_registered():
    app = FastAPI()

    @app.get("/unclassified")
    async def unclassified() -> bool:
        return True

    register_legacy_policies(app)
    routes = [route for route in app.routes if isinstance(route, APIRoute)]
    # Then: registration does not silently assign a default policy.
    assert [r.path for r in routes if policy_of(r.endpoint) is None] == ["/unclassified"]


def test_governance_policy_is_explicit_and_never_registered_as_legacy():
    from app.authz.policies import GOVERNANCE, authz_policy

    app = FastAPI()

    @app.get("/governance")
    @authz_policy(GOVERNANCE)
    async def governance() -> bool:
        return True

    register_legacy_policies(app)
    route = next(
        route for route in app.routes if isinstance(route, APIRoute) and route.path == "/governance"
    )
    assert policy_kind(route.endpoint) == "GOVERNANCE"
