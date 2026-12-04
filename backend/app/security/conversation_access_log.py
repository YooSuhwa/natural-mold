"""Protect private HTTP diagnostics and keep room responses out of caches."""

import logging
import re

AG_UI_ROOT = "/api/conversations/{conversation_id}/ag-ui"
COMPANY_POLICY = "/api/tenants/{tenant_id}/guardrails/conversation-gate"
COMPANY_PREVIEW = COMPANY_POLICY + "/preview"

_AG_UI_PATH = re.compile(r"^/api/conversations/[^/]+/ag-ui(?:/|$)")
_POLICY_PATH = re.compile(r"^/api/tenants/[^/]+/guardrails/conversation-gate(/preview)?/?$")
_GRANT_PATH = re.compile(r"/api/grants/[^/]+/?")
_PRINCIPAL_SEARCH_PATH = re.compile(r"/api/orgs/[^/]+/principals/?")


def room_log_route(path: str) -> str | None:
    for root in ("/api/rooms", "/api/resources/room"):
        if path == root or path.startswith(root + "/"):
            return root
    # The shared revoke URL contains only a grant ID. At access-log time it could
    # belong to a room, even when the request fails before a resource lookup.
    if _GRANT_PATH.fullmatch(path):
        return "/api/grants/{grant_id}"
    # The room invite and transfer dialogs use the organization principal picker.
    if _PRINCIPAL_SEARCH_PATH.fullmatch(path):
        return "/api/orgs/{org_id}/principals"
    return None


def room_response_headers(path: str) -> dict[str, str]:
    # Room access can be revoked between requests, including within one browser session.
    return {"Cache-Control": "private, no-store"} if room_log_route(path) is not None else {}


def private_log_route(template: str) -> bool:
    return (
        template in (COMPANY_POLICY, COMPANY_PREVIEW)
        or template.startswith(AG_UI_ROOT + "/")
        or room_log_route(template) is not None
    )


class ConversationAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        # Uvicorn supplies (client address, method, path with query, HTTP version, status).
        if not isinstance(args, tuple) or len(args) != 5 or not isinstance(args[2], str):
            return True
        path = args[2].partition("?")[0]
        if _AG_UI_PATH.match(path):
            route = AG_UI_ROOT
        elif match := _POLICY_PATH.fullmatch(path):
            route = COMPANY_PREVIEW if match[1] else COMPANY_POLICY
        else:
            route = room_log_route(path)
            if route is None:
                return True
        record.args = ("-", args[1], route, args[3], args[4])
        return True


conversation_access_filter = ConversationAccessFilter()


def room_rate_limit_filter(record: logging.LogRecord) -> bool:
    # SlowAPI shares the limiter bucket (tenant/user) and raw endpoint path with
    # its warning logger after deciding to reject the request.
    args = record.args
    if (
        record.msg == "ratelimit %s (%s) exceeded at endpoint: %s"
        and isinstance(args, tuple)
        and len(args) == 3
        and isinstance(args[2], str)
        and (route := room_log_route(args[2])) is not None
    ):
        record.args = (args[0], "-", route)
    return True
