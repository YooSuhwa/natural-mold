from starlette._utils import get_route_path
from starlette.routing import compile_path
from starlette.types import Scope

from app.security.conversation_access_log import room_log_route

NO_STORE = "private, no-store"
PROTECTED_ROUTES = frozenset(
    {
        ("GET", "/api/admin/tenants/{tenant_id}/exports/{export_id}/download"),
        ("GET", "/api/agents/{agent_id}/image"),
        ("GET", "/api/artifacts/{artifact_id}/content"),
        ("GET", "/api/artifacts/{artifact_id}/download"),
        ("GET", "/api/artifacts/{artifact_id}/proposals/{proposal_id}"),
        ("GET", "/api/artifacts/{artifact_id}/proposals/{proposal_id}/preview"),
        ("GET", "/api/artifacts/{artifact_id}/versions"),
        ("GET", "/api/artifacts/{artifact_id}/versions/{version_id}/fields"),
        ("GET", "/api/artifacts/{artifact_id}/versions/{version_id}/resources"),
        ("GET", "/api/artifacts/{artifact_id}/edit-fields"),
        ("GET", "/api/auth/me/avatar-image"),
        ("GET", "/api/builder/{session_id}/image/{filename}"),
        ("GET", "/api/conversations/{conversation_id}/artifacts/{artifact_id}/content"),
        ("GET", "/api/conversations/{conversation_id}/artifacts/{artifact_id}/download"),
        ("GET", "/api/conversations/{conversation_id}/files/{file_path:path}"),
        (
            "GET",
            "/api/conversations/{conversation_id}/goal/artifacts/{artifact_id}/versions/{version_id}/download",
        ),
        ("GET", "/api/conversations/{conversation_id}/messages/{message_id}/evidence"),
        ("GET", "/api/conversations/{conversation_id}/runs/{run_id}/documents"),
        ("GET", "/api/conversations/{conversation_id}/working-document"),
        ("GET", "/api/documents/attachments"),
        ("GET", "/api/mcp-servers/export"),
        ("GET", "/api/memories/export"),
        ("GET", "/api/notifications/{notification_id}/result"),
        ("GET", "/api/rooms/{room_id}/authors/{kind}/{member_id}/avatar"),
        ("GET", "/api/rooms/{room_id}/files"),
        ("GET", "/api/rooms/{room_id}/files/candidates"),
        ("GET", "/api/rooms/{room_id}/files/candidates/{version_id}/preview"),
        ("GET", "/api/rooms/{room_id}/files/{version_id}/download"),
        ("GET", "/api/rooms/{room_id}/files/{version_id}/preview"),
        ("GET", "/api/shares/{share_token}"),
        ("GET", "/api/shares/{share_token}/artifacts"),
        ("GET", "/api/shares/{share_token}/artifacts/{artifact_id}"),
        ("GET", "/api/shares/{share_token}/artifacts/{artifact_id}/content"),
        ("GET", "/api/shares/{share_token}/artifacts/{artifact_id}/download"),
        ("GET", "/api/shares/{share_token}/messages"),
        ("GET", "/api/skill-builder/{session_id}/files/content"),
        ("GET", "/api/skills/{skill_id}/content"),
        (
            "GET",
            "/api/skills/{skill_id}/evaluations/{evaluation_set_id}/runs/{run_id}/reasons",
        ),
        (
            "GET",
            "/api/skills/{skill_id}/evaluations/{evaluation_set_id}/runs/{run_id}/trials/{trial_id}",
        ),
        ("GET", "/api/skills/{skill_id}/export"),
        ("GET", "/api/skills/{skill_id}/files/{file_path:path}"),
        ("GET", "/api/skills/{skill_id}/revisions/{revision_id}/files/content"),
        ("GET", "/api/tenants/{tenant_id}/agent-register"),
        ("GET", "/api/uploads/{upload_id}"),
        ("GET", "/api/uploads/{upload_id}/metadata"),
        ("GET", "/api/uploads/{upload_id}/content"),
    }
)
_PATTERNS = tuple(compile_path(template)[0] for _, template in PROTECTED_ROUTES)


def response_cache_headers(scope: Scope) -> dict[str, str]:
    path = get_route_path(scope)
    if path.startswith("/api/moldy/private/") or room_log_route(path) is not None:
        return {"Cache-Control": NO_STORE}
    if scope["method"] != "GET":
        return {}
    route = scope.get("route")
    if route is None:
        protected = any(regex.fullmatch(path) for regex in _PATTERNS)
    else:
        protected = ("GET", getattr(route, "path", None)) in PROTECTED_ROUTES
    return {"Cache-Control": NO_STORE} if protected else {}
