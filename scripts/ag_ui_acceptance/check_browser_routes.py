"""Check the browser chat route contract on a candidate server revision."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from re import sub

from fastapi import FastAPI
from starlette.routing import Route

_CONVERSATION = "/api/conversations/{}"
_LANGGRAPH = _CONVERSATION + "/langgraph/threads/{}"
_AG_UI = _CONVERSATION + "/ag-ui"

_RETIRED = {
    ("POST", "/api/agents/{}/conversations/start"),
    ("POST", _CONVERSATION + "/messages"),
    ("POST", _CONVERSATION + "/messages/resume"),
    ("POST", _CONVERSATION + "/messages/edit"),
    ("POST", _CONVERSATION + "/messages/regenerate"),
    ("GET", _CONVERSATION + "/stream"),
    ("GET", _CONVERSATION + "/runs/{}/stream"),
    ("GET", _CONVERSATION + "/runs/{}/ag-ui-stream"),
    ("POST", _CONVERSATION + "/runs/{}/steers"),
    ("POST", _CONVERSATION + "/child-tasks/{}/instructions"),
    ("POST", _LANGGRAPH + "/commands"),
    ("GET", _LANGGRAPH + "/state"),
    ("POST", _LANGGRAPH + "/state"),
    ("POST", _LANGGRAPH + "/history"),
    ("POST", _LANGGRAPH + "/stream/events"),
    ("GET", _CONVERSATION + "/langgraph/state"),
    ("GET", _CONVERSATION + "/history"),
    ("POST", "/threads/{}/history"),
    ("POST", "/threads/{}/runs/{}/cancel"),
    ("POST", "/api/builder/{}/messages"),
    ("POST", "/api/builder/{}/messages/resume"),
    ("POST", "/api/builder/{}/confirm"),
    ("POST", "/api/agents/{}/assistant/message"),
    ("POST", "/api/agents/{}/assistant/message/resume"),
    ("POST", "/api/workflows/{}/assist"),
}

_REQUIRED = {
    ("POST", _AG_UI + "/runs"),
    ("GET", _AG_UI + "/snapshot"),
    ("GET", _AG_UI + "/history-page"),
    ("GET", _AG_UI + "/turn-delta"),
    ("GET", _AG_UI + "/stream"),
    ("GET", _AG_UI + "/events"),
    ("GET", _CONVERSATION + "/messages"),
    ("POST", _CONVERSATION + "/messages/switch-branch"),
    ("GET", _CONVERSATION + "/history-evidence/{}"),
    ("GET", _CONVERSATION + "/files"),
    ("GET", _CONVERSATION + "/artifacts/{}/download"),
    ("POST", "/api/uploads"),
    ("POST", "/api/agents/{}/conversations/draft"),
    ("GET", _CONVERSATION + "/runs/active"),
    ("GET", _CONVERSATION + "/runs/{}"),
    ("POST", _CONVERSATION + "/runs/{}/cancel"),
    ("GET", _CONVERSATION + "/run-inputs"),
    ("POST", _CONVERSATION + "/run-inputs/{}/promote"),
    ("GET", _CONVERSATION + "/runs/{}/steers"),
    ("POST", _CONVERSATION + "/child-tasks/{}/cancel"),
    ("GET", _CONVERSATION + "/child-tasks/{}/wait"),
    ("GET", "/api/builder/{}"),
    ("PUT", "/api/builder/{}/conversation"),
    ("POST", "/api/skill-builder/{}/confirm"),
    ("PUT", "/api/agents/{}/assistant/conversation/{}"),
    ("PUT", "/api/workflows/{}/assist/conversation"),
    ("PUT", "/api/workflows/{}/draft"),
    ("POST", "/api/workflows/{}/runs"),
    ("POST", "/api/triggers/{}/run-now"),
    ("POST", "/api/approvals/{}/decision"),
    ("GET", "/api/shares/{}/messages"),
    ("POST", "/v1/runs/stream"),
    ("POST", "/v1/threads/{}/runs/stream"),
    ("POST", "/v1/chat/completions"),
}


def _path(template: str) -> str:
    return sub(r"\{[^}]+\}", "{}", template.rstrip("/"))


def check_routes(app: FastAPI, *, compatibility: bool) -> dict[str, list[str]]:
    installed = Counter(
        (method, _path(route.path_format))
        for route in app.routes
        if isinstance(route, Route)
        for method in route.methods or ()
    )
    openapi = {
        (method.upper(), _path(template))
        for template, operations in app.openapi()["paths"].items()
        for method in operations
    }
    required = _REQUIRED | _RETIRED if compatibility else _REQUIRED
    forbidden = set() if compatibility else _RETIRED
    return {
        "forbidden_registered": sorted(
            f"{m} {p}" for m, p in forbidden & installed.keys()
        ),
        "forbidden_documented": sorted(f"{m} {p}" for m, p in forbidden & openapi),
        "required_missing_or_duplicated": sorted(
            f"{m} {p}" for m, p in required if installed[m, p] != 1
        ),
        "required_missing_from_openapi": sorted(
            f"{m} {p}" for m, p in required - openapi
        ),
    }


def main() -> int:
    from app.main import app

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-compatibility", action="store_true")
    args = parser.parse_args()
    failures = check_routes(app, compatibility=args.expect_compatibility)
    passed = not any(failures.values())
    print(json.dumps({"passed": passed, **failures}, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
