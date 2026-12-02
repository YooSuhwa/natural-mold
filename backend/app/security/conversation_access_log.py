"""Keep client-supplied identifiers and queries out of conversation access logs."""

import logging
import re

AG_UI_ROOT = "/api/conversations/{conversation_id}/ag-ui"
COMPANY_POLICY = "/api/tenants/{tenant_id}/guardrails/conversation-gate"
COMPANY_PREVIEW = COMPANY_POLICY + "/preview"

_AG_UI_PATH = re.compile(r"^/api/conversations/[^/]+/ag-ui(?:/|$)")
_POLICY_PATH = re.compile(r"^/api/tenants/[^/]+/guardrails/conversation-gate(/preview)?/?$")


def private_log_route(template: str) -> bool:
    return template in (COMPANY_POLICY, COMPANY_PREVIEW) or template.startswith(AG_UI_ROOT + "/")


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
            return True
        record.args = ("-", args[1], route, args[3], args[4])
        return True


conversation_access_filter = ConversationAccessFilter()
