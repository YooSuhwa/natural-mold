"""Room endpoint policies name the room permission and cookie-authenticated writes verify CSRF."""

from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from app.authz.policies import RES, policy_of
from app.dependencies import verify_csrf
from app.main import create_app

ROOM = "/api/rooms/{room_id}"
POLICIES = {
    ("GET", "/authors"): "can_view",
    ("GET", "/office-roster"): "can_view",
    ("GET", "/office-collaboration"): "can_view",
    ("GET", "/authors/{kind}/{member_id}/avatar"): "can_view",
    ("GET", "/agents/{agent_id}/appearance"): "can_view",
    ("PUT", "/agents/{agent_id}/appearance"): "can_view",
    ("POST", "/commands"): "can_view",
    ("GET", "/snapshot"): "can_view",
    ("GET", "/history"): "can_view",
    ("POST", "/read"): "can_view",
    ("GET", "/ag-ui"): "can_view",
    ("GET", "/assignments/{assignment_id}/snapshot"): "can_view",
    ("GET", "/assignments/{assignment_id}/ag-ui"): "can_view",
    ("GET", "/files"): "can_view",
    ("POST", "/files"): "can_edit_room",
    ("GET", "/files/candidates"): "can_view",
    ("GET", "/files/candidates/{version_id}/preview"): "can_view",
    ("POST", "/files/candidates/{version_id}/publish"): "can_post",
    ("GET", "/files/{version_id}/preview"): "can_view",
    ("GET", "/files/{version_id}/download"): "can_view",
    ("POST", "/files/{version_id}/rename"): "can_edit_room",
    ("DELETE", "/files/{version_id}"): "can_revoke",
}


def _has_csrf(dependency: Dependant) -> bool:
    return dependency.call is verify_csrf or any(
        _has_csrf(child) for child in dependency.dependencies
    )


def test_registered_room_routes_use_the_room_permission_and_verify_writes() -> None:
    found = set()
    for route in create_app().routes:
        if not isinstance(route, APIRoute) or not route.path_format.startswith(ROOM + "/"):
            continue
        for method in route.methods:
            key = method, route.path_format.removeprefix(ROOM)
            if key not in POLICIES:
                continue
            assert key not in found, key
            found.add(key)
            assert policy_of(route.endpoint) == RES(
                "room", POLICIES[key], param="room_id", min_visible="can_view"
            ), key
            if method != "GET":
                assert _has_csrf(route.dependant), key
    assert found == POLICIES.keys()
