"""Protect private HTTP diagnostics and keep room responses out of caches."""

import logging
import re

AG_UI_ROOT = "/api/conversations/{conversation_id}/ag-ui"
COMPANY_POLICY = "/api/tenants/{tenant_id}/guardrails/conversation-gate"
COMPANY_PREVIEW = COMPANY_POLICY + "/preview"

_SIGN_IN_CALLBACK = re.compile(
    r"/(?:api/oauth2-credential/callback|api/connections/oauth/callback|auth/callback/[^/]+)/?$"
)
_AG_UI_PATH = re.compile(r"^/api/conversations/[^/]+/ag-ui(?:/|$)")
_POLICY_PATH = re.compile(r"^/api/tenants/[^/]+/guardrails/conversation-gate(/preview)?/?$")
_GRANT_PATH = re.compile(r"/api/grants/[^/]+/?")
_PRINCIPAL_SEARCH_PATH = re.compile(r"/api/orgs/[^/]+/principals/?")


def room_log_route(path: str) -> str | None:
    for root in ("/api/rooms", "/api/resources/room"):
        if path == root or path.startswith(root + "/"):
            return root
    if _GRANT_PATH.fullmatch(path):
        return "/api/grants/{grant_id}"
    if _PRINCIPAL_SEARCH_PATH.fullmatch(path):
        return "/api/orgs/{org_id}/principals"
    return None


def private_log_route(template: str) -> bool:
    return (
        template in (COMPANY_POLICY, COMPANY_PREVIEW)
        or template.startswith("/api/moldy/private/")
        or template.startswith(AG_UI_ROOT + "/")
        or room_log_route(template) is not None
    )


class ConversationAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5 or not isinstance(args[2], str):
            return True
        path = args[2].partition("?")[0]
        if _SIGN_IN_CALLBACK.search(path):
            record.args = (args[0], args[1], path, args[3], args[4])
            return True
        if path.startswith("/api/moldy/private/"):
            route = "/api/moldy/private"
        elif _AG_UI_PATH.match(path):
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
